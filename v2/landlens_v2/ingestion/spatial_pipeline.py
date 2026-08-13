"""Config-driven spatial-layer ingestion and reconciliation."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from .source_contracts import (
    SourceContractError,
    ValidatedSourceManifest,
    validate_feature_contract,
    validate_manifest_artifact,
    validate_manifest_feature_count,
    validate_source_manifest,
)
from .sources import (
    VECTOR_SUFFIXES,
    describe_artifact,
    json_safe_mapping,
    prepare_source,
    read_vector_features,
    validate_complete_acquisition_artifact,
)
from .spatial_config import SpatialLayerAdapter
from .spatial_geometry import SpatialGeometryError, normalize_spatial_geometry
from .spatial_repository import SpatialFeatureWrite, SpatialLayerRepository


@dataclass(frozen=True, slots=True)
class SpatialLayerIngestionRequest:
    path: Path
    effective_date: date
    source_uri: str | None = None
    archive_member: str | None = None
    source_layer: str | None = None
    maximum_rejection_rate: Decimal = Decimal("0")
    complete_snapshot: bool = False

    def __post_init__(self) -> None:
        if not Decimal("0") <= self.maximum_rejection_rate <= Decimal("1"):
            raise ValueError("maximum_rejection_rate must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class SpatialLayerReconciliation:
    report_version: str
    adapter_key: str
    layer_key: str
    effective_date: date
    status: str
    dataset_id: UUID
    artifact_id: UUID
    ingestion_job_id: UUID
    artifact_sha256: str
    counts: Mapping[str, int]
    rejections: tuple[Mapping[str, Any], ...]
    started_at: datetime
    finished_at: datetime

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        for key in ("effective_date", "started_at", "finished_at"):
            value[key] = value[key].isoformat()
        for key in ("dataset_id", "artifact_id", "ingestion_job_id"):
            value[key] = str(value[key])
        return value

    def write_json(self, path: str | Path) -> None:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_name(f".{output.name}.part")
        temporary.write_text(json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n")
        temporary.replace(output)


class SpatialLayerIngestionFailed(RuntimeError):
    def __init__(self, report: SpatialLayerReconciliation, cause: Exception) -> None:
        super().__init__(str(cause))
        self.report = report


class SpatialLayerIngestionPipeline:
    def __init__(self, adapter: SpatialLayerAdapter, repository: SpatialLayerRepository) -> None:
        self.adapter = adapter
        self.repository = repository

    async def run(self, request: SpatialLayerIngestionRequest) -> SpatialLayerReconciliation:
        started_at = datetime.now(UTC)
        if request.complete_snapshot and self.adapter.source_contract is None:
            raise SourceContractError(
                "complete spatial snapshots require an adapter with a strict source contract"
            )
        validated_manifest = self._preflight_strict_source(request)
        artifact = describe_artifact(
            request.path,
            effective_date=request.effective_date,
            role="spatial_layer",
            source_uri=request.source_uri or self.adapter.source_url,
        )
        validate_manifest_artifact(validated_manifest, request.path, artifact.sha256)
        await self.repository.acquire_write_lock()
        dataset_id = await self.repository.register_dataset(self.adapter)
        artifact_id = await self.repository.register_artifact(dataset_id, artifact)
        parameters = {
            "adapter_key": self.adapter.adapter_key,
            "adapter_version": self.adapter.adapter_version,
            "layer_key": self.adapter.layer_key,
            "effective_date": request.effective_date.isoformat(),
            "artifact_sha256": artifact.sha256,
            "source_layer": request.source_layer,
            "complete_snapshot": request.complete_snapshot,
        }
        job_id = await self.repository.start_job(
            dataset_id,
            artifact_id,
            parameters,
        )
        counts = {
            "source_features": 0,
            "accepted": 0,
            "rejected": 0,
            "created": 0,
            "updated": 0,
            "unchanged": 0,
            "repaired_geometries": 0,
            "duplicate_source_keys": 0,
            "removed": 0,
        }
        rejections: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        try:
            layer_id = await self.repository.upsert_layer(
                dataset_id,
                self.adapter,
                request.effective_date,
                complete_snapshot=request.complete_snapshot,
            )
            with prepare_source(
                artifact,
                allowed_suffixes=VECTOR_SUFFIXES,
                member=request.archive_member,
            ) as prepared:
                for feature in read_vector_features(prepared.data_path, layer=request.source_layer):
                    counts["source_features"] += 1
                    source_key: str | None = None
                    try:
                        source_key = self.adapter.source_key(feature.properties)
                        if source_key in seen_keys:
                            counts["duplicate_source_keys"] += 1
                            raise ValueError("duplicate source key in artifact")
                        geometry = normalize_spatial_geometry(
                            feature.geometry,
                            source_crs=feature.source_crs,
                            adapter=self.adapter,
                        )
                        if self.adapter.source_contract is not None:
                            validate_feature_contract(
                                self.adapter.source_contract,
                                properties=feature.properties,
                                geometry_4326=geometry.geojson_4326,
                                geometry_type=geometry.geometry_type,
                                sequence=feature.sequence,
                            )
                        attributes = json_safe_mapping(
                            self.adapter.retained_attributes(feature.properties)
                        )
                        # A rejected feature is not proof that a previously accepted
                        # source key is current. Track only fully validated records.
                        seen_keys.add(source_key)
                        result = await self.repository.upsert_feature(
                            dataset_id=dataset_id,
                            artifact_id=artifact_id,
                            artifact_bundle_fingerprint=artifact.sha256,
                            job_id=job_id,
                            layer_id=layer_id,
                            feature=SpatialFeatureWrite(
                                source_key=source_key,
                                geometry_wkb_4326=geometry.wkb_4326,
                                attributes=attributes,
                                source_crs=geometry.source_crs,
                                geometry_type=geometry.geometry_type,
                                repaired=geometry.repaired,
                            ),
                        )
                        counts["accepted"] += 1
                        counts["created"] += int(result.created)
                        counts["updated"] += int(result.updated)
                        counts["unchanged"] += int(not result.created and not result.updated)
                        counts["repaired_geometries"] += int(geometry.repaired)
                    except (ValueError, SpatialGeometryError, SourceContractError) as exc:
                        counts["rejected"] += 1
                        rejections.append(
                            {
                                "sequence": feature.sequence,
                                "source_key": source_key,
                                "reason": str(exc),
                            }
                        )
            validate_manifest_artifact(validated_manifest, request.path, artifact.sha256)
            validate_manifest_feature_count(validated_manifest, counts["source_features"])
            rate = Decimal(counts["rejected"]) / Decimal(max(counts["source_features"], 1))
            if rate > request.maximum_rejection_rate:
                raise RuntimeError(
                    f"rejection rate {rate:.4f} exceeded {request.maximum_rejection_rate:.4f}"
                )
            if request.complete_snapshot:
                # Reconciliation is destructive, so it is an explicit operator
                # assertion made only after the release passed all validation.
                # Any rejected feature makes that assertion unsafe even when the
                # configured rejection threshold would otherwise permit the load.
                if counts["rejected"]:
                    raise RuntimeError(
                        "complete snapshots cannot reconcile while any feature is rejected"
                    )
                if validated_manifest is None:
                    validate_complete_acquisition_artifact(
                        request.path,
                        counts["source_features"],
                    )
                counts["removed"] = await self.repository.remove_missing_features(
                    layer_id=layer_id, retained_source_keys=seen_keys
                )
            await self.repository.finish_job(
                job_id,
                status="succeeded",
                seen=counts["source_features"],
                loaded=counts["accepted"],
                rejected=counts["rejected"],
                errors=rejections,
            )
        except Exception as exc:
            await self.repository.rollback()
            rejections.append({"sequence": 0, "source_key": None, "reason": str(exc)})
            await self.repository.record_failed_job(
                adapter=self.adapter,
                artifact=artifact,
                parameters=parameters,
                seen=counts["source_features"],
                rejected=counts["rejected"],
                errors=rejections,
            )
            report = SpatialLayerReconciliation(
                report_version="1.0",
                adapter_key=self.adapter.adapter_key,
                layer_key=self.adapter.layer_key,
                effective_date=request.effective_date,
                status="failed",
                dataset_id=dataset_id,
                artifact_id=artifact_id,
                ingestion_job_id=job_id,
                artifact_sha256=artifact.sha256,
                counts=counts,
                rejections=tuple(rejections),
                started_at=started_at,
                finished_at=datetime.now(UTC),
            )
            raise SpatialLayerIngestionFailed(report, exc) from exc
        return SpatialLayerReconciliation(
            report_version="1.0",
            adapter_key=self.adapter.adapter_key,
            layer_key=self.adapter.layer_key,
            effective_date=request.effective_date,
            status="succeeded",
            dataset_id=dataset_id,
            artifact_id=artifact_id,
            ingestion_job_id=job_id,
            artifact_sha256=artifact.sha256,
            counts=counts,
            rejections=tuple(rejections),
            started_at=started_at,
            finished_at=datetime.now(UTC),
        )

    def _preflight_strict_source(
        self, request: SpatialLayerIngestionRequest
    ) -> ValidatedSourceManifest | None:
        contract = self.adapter.source_contract
        if contract is None:
            return None
        manifest = validate_source_manifest(
            request.path,
            adapter_key=self.adapter.adapter_key,
            adapter_version=self.adapter.adapter_version,
            contract=contract,
            source_uri=request.source_uri or self.adapter.source_url,
            coverage=self.adapter.coverage,
            coverage_complete=(self.adapter.coverage_complete or request.complete_snapshot),
            effective_date=request.effective_date,
        )
        artifact = describe_artifact(
            request.path,
            effective_date=request.effective_date,
            role="spatial_layer_preflight",
            source_uri=request.source_uri or self.adapter.source_url,
        )
        observed = 0
        seen_keys: set[str] = set()
        with prepare_source(
            artifact,
            allowed_suffixes=VECTOR_SUFFIXES,
            member=request.archive_member,
        ) as prepared:
            for feature in read_vector_features(prepared.data_path, layer=request.source_layer):
                observed += 1
                source_key = self.adapter.source_key(feature.properties)
                if source_key in seen_keys:
                    raise SourceContractError(
                        f"feature {feature.sequence} duplicates source key {source_key!r}"
                    )
                seen_keys.add(source_key)
                geometry = normalize_spatial_geometry(
                    feature.geometry,
                    source_crs=feature.source_crs,
                    adapter=self.adapter,
                )
                validate_feature_contract(
                    contract,
                    properties=feature.properties,
                    geometry_4326=geometry.geojson_4326,
                    geometry_type=geometry.geometry_type,
                    sequence=feature.sequence,
                )
        validate_manifest_feature_count(manifest, observed)
        return manifest
