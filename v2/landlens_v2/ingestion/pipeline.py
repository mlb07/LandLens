"""Idempotent county parcel ingestion orchestration."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from .adapters import CountyAdapter
from .geometry import GeometryNormalizationError, normalize_geometry
from .repository import IngestionRepository
from .source_contracts import (
    SourceContractError,
    ValidatedSourceManifest,
    validate_feature_contract,
    validate_manifest_artifact,
    validate_manifest_feature_count,
    validate_source_manifest,
)
from .sources import (
    ATTRIBUTE_SUFFIXES,
    VECTOR_SUFFIXES,
    describe_artifact,
    json_safe_mapping,
    prepare_source,
    read_attribute_records,
    read_vector_features,
    validate_complete_acquisition_artifact,
)
from .types import IngestionCounters, NormalizedParcel, Rejection, VectorFeature

INGESTION_CODE_VERSION = "landlens-county-parcel-ingestion/2026-08-13.3"


@dataclass(frozen=True, slots=True)
class IngestionRequest:
    geometry_path: Path
    effective_date: date
    geometry_source_uri: str | None = None
    attributes_path: Path | None = None
    attributes_source_uri: str | None = None
    geometry_member: str | None = None
    attributes_member: str | None = None
    geometry_layer: str | None = None
    attributes_layer: str | None = None
    maximum_rejection_rate: Decimal = Decimal("1")
    complete_snapshot: bool = False

    def __post_init__(self) -> None:
        if not Decimal("0") <= self.maximum_rejection_rate <= Decimal("1"):
            raise ValueError("maximum_rejection_rate must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    report_version: str
    adapter_key: str
    adapter_version: str
    county_fips: str
    effective_date: date
    started_at: datetime
    finished_at: datetime
    status: str
    dataset_id: UUID
    ingestion_job_id: UUID
    artifacts: tuple[Mapping[str, Any], ...]
    counts: Mapping[str, int]
    acreage: Mapping[str, str | None]
    join_failures: Mapping[str, int]
    rejections: tuple[Rejection, ...]
    limitations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return _json_compatible(asdict(self))

    def write_json(self, path: str | Path) -> None:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        # Write atomically so report consumers never observe partial JSON.
        temporary = output.with_name(f".{output.name}.tmp")
        temporary.write_text(
            json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        temporary.replace(output)


class IngestionPipeline:
    def __init__(self, adapter: CountyAdapter, repository: IngestionRepository) -> None:
        self.adapter = adapter
        self.repository = repository

    async def run(self, request: IngestionRequest) -> ReconciliationReport:
        started_at = datetime.now(UTC)
        if request.complete_snapshot and self.adapter.source_contract is None:
            raise SourceContractError(
                "complete parcel snapshots require an adapter with a strict source contract"
            )
        validated_manifest, duplicate_source_counts = self._preflight_strict_geometry_source(
            request
        )
        validated_attribute_manifest = self._preflight_strict_attribute_source(request)
        geometry_artifact = describe_artifact(
            request.geometry_path,
            effective_date=request.effective_date,
            role="parcel_geometry",
            source_uri=request.geometry_source_uri or self.adapter.dataset.source_url,
        )
        validate_manifest_artifact(
            validated_manifest, request.geometry_path, geometry_artifact.sha256
        )
        attribute_artifact = (
            describe_artifact(
                request.attributes_path,
                effective_date=request.effective_date,
                role="parcel_attributes",
                source_uri=request.attributes_source_uri or self.adapter.dataset.source_url,
            )
            if request.attributes_path is not None
            else None
        )
        if attribute_artifact is not None and request.attributes_path is not None:
            validate_manifest_artifact(
                validated_attribute_manifest,
                request.attributes_path,
                attribute_artifact.sha256,
            )
        await self.repository.acquire_write_lock(self.adapter)
        dataset_id = await self.repository.register_dataset(self.adapter)
        geometry_artifact_id = await self.repository.register_artifact(
            dataset_id, geometry_artifact
        )
        attribute_artifact_id = (
            await self.repository.register_artifact(dataset_id, attribute_artifact)
            if attribute_artifact is not None
            else None
        )
        parameters = {
            "adapter_key": self.adapter.adapter_key,
            "adapter_version": self.adapter.adapter_version,
            "effective_date": request.effective_date.isoformat(),
            "geometry_artifact_sha256": geometry_artifact.sha256,
            "attributes_artifact_sha256": attribute_artifact.sha256 if attribute_artifact else None,
            "attributes_artifact_id": str(attribute_artifact_id) if attribute_artifact_id else None,
            "geometry_layer": request.geometry_layer,
            "attributes_layer": request.attributes_layer,
            "complete_snapshot": request.complete_snapshot,
        }
        job_id = await self.repository.start_job(
            dataset_id,
            geometry_artifact_id,
            code_version=INGESTION_CODE_VERSION,
            parameters=parameters,
        )
        counters = IngestionCounters()
        rejections: list[Rejection] = []
        status = "failed"
        try:
            attribute_records: dict[str, Mapping[str, Any]] = {}
            if attribute_artifact is not None:
                with prepare_source(
                    attribute_artifact,
                    allowed_suffixes=ATTRIBUTE_SUFFIXES,
                    member=request.attributes_member,
                ) as prepared_attributes:
                    attribute_records = self._read_attributes(
                        prepared_attributes.data_path,
                        layer=request.attributes_layer,
                        rejections=rejections,
                    )

            seen_source_ids: set[str] = set()
            with prepare_source(
                geometry_artifact,
                allowed_suffixes=VECTOR_SUFFIXES,
                member=request.geometry_member,
            ) as prepared_geometry:
                features = read_vector_features(
                    prepared_geometry.data_path, layer=request.geometry_layer
                )
                for feature, raw_feature_count in _coalesce_duplicate_features(
                    features,
                    adapter=self.adapter,
                    duplicate_source_counts=duplicate_source_counts,
                ):
                    counters.source_features += raw_feature_count
                    counters.duplicate_source_identifiers += raw_feature_count - 1
                    source_identifier: str | None = None
                    try:
                        source_identifier, verbatim_identifier = self.adapter.source_identifier(
                            feature.properties
                        )
                        if source_identifier in seen_source_ids:
                            raise ParcelRejectionError(
                                "duplicate_source_identifier",
                                "source identifier remains duplicated after geometry coalescing",
                            )
                        properties = dict(feature.properties)
                        attribute_contributed_fields: tuple[str, ...] = ()
                        if attribute_records:
                            joined = attribute_records.pop(source_identifier, None)
                            if joined is None:
                                counters.unmatched_geometry_records += 1
                            else:
                                counters.matched_attributes += 1
                                # Empty cells mean "not supplied", not
                                # "erase a fact already present in the
                                # geometry release". This also keeps the
                                # bundle fingerprint truthful: an attribute
                                # artifact is included only when it supplied
                                # a persisted canonical value.
                                properties, supplied_attributes = _merge_attribute_corrections(
                                    self.adapter,
                                    properties,
                                    joined,
                                )
                                attribute_contributed_fields = (
                                    self.adapter.contributed_attribute_fields(
                                        properties, supplied_attributes
                                    )
                                )
                        normalized = self._normalize_parcel(
                            sequence=feature.sequence,
                            source_identifier=source_identifier,
                            verbatim_identifier=verbatim_identifier,
                            properties=properties,
                            geometry=feature.geometry,
                            source_crs=feature.source_crs,
                            attribute_contributed_fields=attribute_contributed_fields,
                        )
                        if self.adapter.source_contract is not None:
                            validate_feature_contract(
                                self.adapter.source_contract,
                                properties=feature.properties,
                                geometry_4326=normalized.geometry_geojson_4326,
                                geometry_type=str(normalized.geometry_geojson_4326.get("type")),
                                sequence=feature.sequence,
                            )
                        # Only a fully normalized record proves that this source
                        # identifier is present in the release.
                        seen_source_ids.add(source_identifier)
                        persisted = await self.repository.persist_parcel(
                            adapter=self.adapter,
                            dataset_id=dataset_id,
                            artifact_id=geometry_artifact_id,
                            attribute_artifact_id=attribute_artifact_id,
                            source_bundle_fingerprint=_source_bundle_fingerprint(
                                geometry_artifact.sha256,
                                attribute_artifact.sha256
                                if attribute_artifact is not None and attribute_contributed_fields
                                else None,
                                interpretation_fingerprint=self.adapter.interpretation_fingerprint,
                                code_version=INGESTION_CODE_VERSION,
                            ),
                            job_id=job_id,
                            effective_date=request.effective_date,
                            parcel=normalized,
                        )
                        counters.accepted += 1
                        counters.created_parcels += int(persisted.created)
                        counters.reused_parcels += int(not persisted.created)
                        counters.created_snapshots += int(persisted.snapshot_created)
                        counters.unchanged_snapshots += int(not persisted.snapshot_created)
                        counters.repaired_geometries += int(normalized.geometry_was_repaired)
                        counters.total_gis_acres += normalized.gis_acres
                        if normalized.appraisal_acres is not None:
                            counters.total_appraisal_acres += normalized.appraisal_acres
                    except (
                        ValueError,
                        GeometryNormalizationError,
                        ParcelRejectionError,
                        SourceContractError,
                    ) as exc:
                        counters.rejected += 1
                        code = (
                            exc.code if isinstance(exc, ParcelRejectionError) else _error_code(exc)
                        )
                        rejections.append(
                            Rejection(
                                sequence=feature.sequence,
                                source_identifier=source_identifier,
                                reason_code=code,
                                detail=str(exc),
                            )
                        )
            counters.unmatched_attribute_records = len(attribute_records)
            validate_manifest_artifact(
                validated_manifest, request.geometry_path, geometry_artifact.sha256
            )
            if attribute_artifact is not None and request.attributes_path is not None:
                validate_manifest_artifact(
                    validated_attribute_manifest,
                    request.attributes_path,
                    attribute_artifact.sha256,
                )
            validate_manifest_feature_count(validated_manifest, counters.source_features)
            rejection_rate = Decimal(counters.rejected) / Decimal(max(counters.source_features, 1))
            if rejection_rate > request.maximum_rejection_rate:
                raise RejectionThresholdExceeded(
                    f"rejection rate {rejection_rate:.4f} exceeded threshold "
                    f"{request.maximum_rejection_rate:.4f}"
                )
            retired_parcels = 0
            if request.complete_snapshot:
                if counters.rejected:
                    raise RejectionThresholdExceeded(
                        "complete parcel snapshots cannot reconcile while any record is rejected"
                    )
                if validated_manifest is None:
                    validate_complete_acquisition_artifact(
                        request.geometry_path,
                        counters.source_features,
                    )
                retired_parcels = await self.repository.retire_missing_parcels(
                    adapter=self.adapter,
                    dataset_id=dataset_id,
                    effective_date=request.effective_date,
                    retained_source_identifiers=seen_source_ids,
                )
            status = "succeeded"
            await self.repository.finish_job(
                job_id,
                status=status,
                records_seen=counters.source_features,
                records_loaded=counters.accepted,
                records_rejected=counters.rejected,
                errors=[asdict(value) for value in rejections],
            )
        except Exception as exc:
            await self.repository.rollback()
            rejections.append(
                Rejection(
                    sequence=0,
                    source_identifier=None,
                    reason_code="job_failed",
                    detail=str(exc),
                )
            )
            await self.repository.record_failed_job(
                adapter=self.adapter,
                artifact=geometry_artifact,
                code_version=INGESTION_CODE_VERSION,
                parameters=parameters,
                seen=counters.source_features,
                rejected=counters.rejected,
                errors=[asdict(value) for value in rejections],
            )
            raise

        artifacts = [_artifact_report(geometry_artifact, geometry_artifact_id)]
        if attribute_artifact is not None and attribute_artifact_id is not None:
            artifacts.append(_artifact_report(attribute_artifact, attribute_artifact_id))
        appraisal_total = counters.total_appraisal_acres
        acreage_difference = counters.total_gis_acres - appraisal_total
        return ReconciliationReport(
            report_version="1.0",
            adapter_key=self.adapter.adapter_key,
            adapter_version=self.adapter.adapter_version,
            county_fips=self.adapter.county_fips,
            effective_date=request.effective_date,
            started_at=started_at,
            finished_at=datetime.now(UTC),
            status=status,
            dataset_id=dataset_id,
            ingestion_job_id=job_id,
            artifacts=tuple(artifacts),
            counts={
                "source_features": counters.source_features,
                "accepted": counters.accepted,
                "rejected": counters.rejected,
                "created_parcels": counters.created_parcels,
                "reused_parcels": counters.reused_parcels,
                "created_snapshots": counters.created_snapshots,
                "unchanged_snapshots": counters.unchanged_snapshots,
                "repaired_geometries": counters.repaired_geometries,
                "duplicate_source_identifiers": counters.duplicate_source_identifiers,
                "retired_parcels": retired_parcels,
            },
            acreage={
                "gis_total": str(counters.total_gis_acres),
                "appraisal_total": str(appraisal_total) if appraisal_total else None,
                "gis_minus_appraisal": str(acreage_difference) if appraisal_total else None,
            },
            join_failures={
                "matched": counters.matched_attributes,
                "geometry_without_attributes": counters.unmatched_geometry_records,
                "attributes_without_geometry": counters.unmatched_attribute_records,
            },
            rejections=tuple(rejections),
            limitations=self.adapter.dataset.limitations,
        )

    def _preflight_strict_geometry_source(
        self, request: IngestionRequest
    ) -> tuple[ValidatedSourceManifest | None, Mapping[str, int]]:
        contract = self.adapter.source_contract
        if contract is None:
            return None, {}
        coverage = {
            "country": "US",
            "state_codes": [self.adapter.state_code],
            "county_fips": [self.adapter.county_fips],
        }
        manifest = validate_source_manifest(
            request.geometry_path,
            adapter_key=self.adapter.adapter_key,
            adapter_version=self.adapter.adapter_version,
            contract=contract,
            source_uri=request.geometry_source_uri or self.adapter.dataset.source_url,
            coverage=coverage,
            coverage_complete=request.complete_snapshot,
            effective_date=request.effective_date,
        )
        artifact = describe_artifact(
            request.geometry_path,
            effective_date=request.effective_date,
            role="parcel_geometry_preflight",
            source_uri=request.geometry_source_uri or self.adapter.dataset.source_url,
        )
        observed = 0
        source_identifier_counts: Counter[str] = Counter()
        with prepare_source(
            artifact,
            allowed_suffixes=VECTOR_SUFFIXES,
            member=request.geometry_member,
        ) as prepared:
            for feature in read_vector_features(prepared.data_path, layer=request.geometry_layer):
                observed += 1
                source_identifier, _verbatim = self.adapter.source_identifier(feature.properties)
                source_identifier_counts[source_identifier] += 1
                normalized = normalize_geometry(
                    feature.geometry,
                    source_crs=feature.source_crs,
                    adapter=self.adapter,
                )
                validate_feature_contract(
                    contract,
                    properties=feature.properties,
                    geometry_4326=normalized.geojson_4326,
                    geometry_type=str(normalized.geojson_4326.get("type")),
                    sequence=feature.sequence,
                )
        validate_manifest_feature_count(manifest, observed)
        return manifest, {
            source_identifier: count
            for source_identifier, count in source_identifier_counts.items()
            if count > 1
        }

    def _preflight_strict_attribute_source(
        self, request: IngestionRequest
    ) -> ValidatedSourceManifest | None:
        contract = self.adapter.source_contract
        if contract is None or request.attributes_path is None:
            return None
        coverage = {
            "country": "US",
            "state_codes": [self.adapter.state_code],
            "county_fips": [self.adapter.county_fips],
        }
        manifest = validate_source_manifest(
            request.attributes_path,
            adapter_key=self.adapter.adapter_key,
            adapter_version=self.adapter.adapter_version,
            contract=contract,
            source_uri=request.attributes_source_uri or self.adapter.dataset.source_url,
            coverage=coverage,
            coverage_complete=False,
            effective_date=request.effective_date,
        )
        artifact = describe_artifact(
            request.attributes_path,
            effective_date=request.effective_date,
            role="parcel_attributes_preflight",
            source_uri=request.attributes_source_uri or self.adapter.dataset.source_url,
        )
        observed = 0
        with prepare_source(
            artifact,
            allowed_suffixes=ATTRIBUTE_SUFFIXES,
            member=request.attributes_member,
        ) as prepared:
            for properties in read_attribute_records(
                prepared.data_path, layer=request.attributes_layer
            ):
                observed += 1
                if self.adapter.attribute_join_identifier(properties) is None:
                    raise SourceContractError(
                        f"attribute record {observed} has no configured source identifier"
                    )
        validate_manifest_feature_count(manifest, observed)
        return manifest

    def _read_attributes(
        self,
        path: Path,
        *,
        layer: str | None,
        rejections: list[Rejection],
    ) -> dict[str, Mapping[str, Any]]:
        records: dict[str, Mapping[str, Any]] = {}
        for sequence, properties in enumerate(read_attribute_records(path, layer=layer), start=1):
            source_identifier = self.adapter.attribute_join_identifier(properties)
            if source_identifier is None:
                rejections.append(
                    Rejection(
                        sequence=sequence,
                        source_identifier=None,
                        reason_code="attribute_missing_join_identifier",
                        detail="attribute record has no configured join identifier",
                    )
                )
                continue
            if source_identifier in records:
                raise ValueError(
                    f"duplicate attribute join identifier {source_identifier!r}; join is ambiguous"
                )
            records[source_identifier] = json_safe_mapping(properties)
        return records

    def _normalize_parcel(
        self,
        *,
        sequence: int,
        source_identifier: str,
        verbatim_identifier: str,
        properties: Mapping[str, Any],
        geometry: Mapping[str, Any] | None,
        source_crs: str | None,
        attribute_contributed_fields: tuple[str, ...] = (),
    ) -> NormalizedParcel:
        normalized_geometry = normalize_geometry(
            geometry, source_crs=source_crs, adapter=self.adapter
        )
        attributes = self.adapter.canonical_attributes(properties)
        return NormalizedParcel(
            source_identifier=source_identifier,
            source_identifier_verbatim=verbatim_identifier,
            source_sequence=sequence,
            geometry_wkb_4326=normalized_geometry.wkb_4326,
            geometry_geojson_4326=normalized_geometry.geojson_4326,
            gis_acres=normalized_geometry.gis_acres,
            appraisal_acres=attributes["appraisal_acres"],
            situs_address=_optional_text(attributes["situs_address"]),
            legal_description=_optional_text(attributes["legal_description"]),
            land_use_code=_optional_text(attributes["land_use_code"]),
            market_value=attributes["market_value"],
            appraised_value=attributes["appraised_value"],
            assessed_value=attributes["assessed_value"],
            land_value=attributes["land_value"],
            improvement_value=attributes["improvement_value"],
            building_count=attributes["building_count"],
            agricultural_exemption=attributes["agricultural_exemption"],
            raw_attributes=json_safe_mapping(self.adapter.safe_source_attributes(properties)),
            attribute_contributed_fields=attribute_contributed_fields,
            geometry_was_repaired=normalized_geometry.repaired,
            source_crs=normalized_geometry.source_crs,
        )


class ParcelRejectionError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class RejectionThresholdExceeded(RuntimeError):
    pass


def _coalesce_duplicate_features(
    features: Iterable[VectorFeature],
    *,
    adapter: CountyAdapter,
    duplicate_source_counts: Mapping[str, int],
) -> Iterator[tuple[VectorFeature, int]]:
    """Dissolve publisher-split geometry rows for one appraisal identifier.

    Some certified parcel shapefiles represent a single legal/appraisal parcel
    with multiple polygon records carrying identical approved attributes. The
    canonical store has one parcel per publisher identifier, so those pieces
    must become one MultiPolygon rather than either duplicating identity or
    dropping acreage. Conflicting attributes remain a hard failure.
    """

    pending: dict[str, list[VectorFeature]] = {}
    for feature in features:
        source_identifier, _verbatim = adapter.source_identifier(feature.properties)
        expected_count = duplicate_source_counts.get(source_identifier, 1)
        if expected_count == 1:
            yield feature, 1
            continue
        group = pending.setdefault(source_identifier, [])
        group.append(feature)
        if len(group) == expected_count:
            yield _merge_duplicate_features(group, adapter=adapter), expected_count
            del pending[source_identifier]
    if pending:
        identifiers = ", ".join(sorted(pending))
        raise SourceContractError(
            "source identifier occurrence counts changed after preflight: " + identifiers
        )


def _merge_duplicate_features(
    features: list[VectorFeature], *, adapter: CountyAdapter
) -> VectorFeature:
    from shapely import is_valid, make_valid, unary_union
    from shapely.geometry import mapping, shape

    first = features[0]
    expected_properties = json_safe_mapping(adapter.safe_source_attributes(first.properties))
    if any(
        json_safe_mapping(adapter.safe_source_attributes(feature.properties)) != expected_properties
        for feature in features[1:]
    ):
        source_identifier, _verbatim = adapter.source_identifier(first.properties)
        raise SourceContractError(
            f"duplicate source identifier {source_identifier!r} has conflicting approved attributes"
        )
    if any(feature.source_crs != first.source_crs for feature in features[1:]):
        raise SourceContractError("duplicate source geometry records have conflicting CRS values")
    geometries = []
    for feature in features:
        if feature.geometry is None:
            raise GeometryNormalizationError("duplicate source geometry record is null")
        geometry = shape(feature.geometry)
        geometries.append(geometry if is_valid(geometry) else make_valid(geometry))
    merged = unary_union(geometries)
    return VectorFeature(
        sequence=min(feature.sequence for feature in features),
        properties=first.properties,
        geometry=mapping(merged),
        source_crs=first.source_crs,
        source_layer=first.source_layer,
    )


def _source_bundle_fingerprint(
    geometry_checksum: str,
    attribute_checksum: str | None,
    *,
    interpretation_fingerprint: str,
    code_version: str,
) -> str:
    payload = json.dumps(
        {
            "geometry": geometry_checksum,
            "attributes": attribute_checksum,
            "interpretation": interpretation_fingerprint,
            "code_version": code_version,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _nonblank_attributes(values: Mapping[str, Any]) -> dict[str, Any]:
    return {
        str(key): value
        for key, value in values.items()
        if value is not None and str(value).strip() != ""
    }


def _merge_attribute_corrections(
    adapter: CountyAdapter,
    geometry_properties: Mapping[str, Any],
    attribute_properties: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply valid joined facts at the canonical-field level.

    A joined release is authoritative for a fact only when one of its aliases
    parses to a valid canonical value. The winning joined alias replaces every
    geometry alias for that fact, so a lower-priority joined alias cannot be
    shadowed by a higher-priority geometry alias. Blank/invalid joined values
    preserve the geometry fact and do not enter artifact lineage.
    """

    merged = dict(geometry_properties)
    supplied = _nonblank_attributes(attribute_properties)
    accepted: dict[str, Any] = {}
    for canonical_name, aliases in adapter.field_aliases.items():
        valid_joined_aliases: dict[str, Any] = {}
        for alias in aliases:
            if alias not in supplied:
                continue
            try:
                value = adapter.canonical_attributes({alias: supplied[alias]}).get(canonical_name)
            except ValueError as exc:
                if "cannot be negative" not in str(exc):
                    raise
                continue
            if value is not None:
                valid_joined_aliases[alias] = supplied[alias]
        if not valid_joined_aliases:
            continue
        # Validate the joined aliases as one fact. This preserves a valid lower-
        # priority alias when an earlier one is malformed, while rejecting two
        # different valid values instead of silently choosing whichever appears
        # first in configuration order.
        candidate_value = adapter.canonical_attributes(valid_joined_aliases).get(canonical_name)
        if candidate_value is None:
            continue
        winning_alias = next(
            alias
            for alias in aliases
            if alias in valid_joined_aliases
            and adapter.canonical_attributes({alias: valid_joined_aliases[alias]}).get(
                canonical_name
            )
            == candidate_value
        )
        for existing_alias in aliases:
            merged.pop(existing_alias, None)
        merged[winning_alias] = valid_joined_aliases[winning_alias]
        accepted[winning_alias] = valid_joined_aliases[winning_alias]
    return merged, accepted


def _error_code(exc: Exception) -> str:
    if isinstance(exc, GeometryNormalizationError):
        return "invalid_geometry"
    if "identifier" in str(exc).lower():
        return "missing_source_identifier"
    return "invalid_record"


def _artifact_report(artifact: Any, artifact_id: UUID) -> dict[str, Any]:
    return {
        "artifact_id": str(artifact_id),
        "role": artifact.role,
        "filename": artifact.original_filename,
        "source_uri": artifact.source_uri,
        "sha256": artifact.sha256,
        "byte_size": artifact.byte_size,
    }


def _json_compatible(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_compatible(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_compatible(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    return value
