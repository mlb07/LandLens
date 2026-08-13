"""Create or augment a checksum-bound manifest with an operator source assertion."""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from .acquisition import _atomic_json, _exclusive_output_lock
from .adapters import load_county_adapter
from .source_contracts import build_operator_assertion
from .sources import sha256_file
from .spatial_config import load_spatial_layer_adapter


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="landlens-assert-source",
        description=(
            "Record a human-reviewed source/geography assertion for an official local artifact, "
            "preserving an existing ArcGIS acquisition manifest. This never claims publisher "
            "verification automatically."
        ),
    )
    parser.add_argument("--adapter", type=Path, required=True)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--adapter-type", choices=("county", "spatial"), required=True)
    parser.add_argument("--expected-feature-count", type=int, required=True)
    parser.add_argument("--effective-date", type=date.fromisoformat, required=True)
    parser.add_argument("--asserted-by", required=True)
    parser.add_argument("--basis", required=True)
    parser.add_argument("--coverage-complete-reviewed", action="store_true")
    parser.add_argument("--coverage-basis")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    artifact = args.artifact.expanduser().resolve(strict=True)
    if args.adapter_type == "county":
        adapter = load_county_adapter(args.adapter)
        coverage = {
            "country": "US",
            "state_codes": [adapter.state_code],
            "county_fips": [adapter.county_fips],
        }
    else:
        adapter = load_spatial_layer_adapter(args.adapter)
        coverage = dict(adapter.coverage)
    contract = adapter.source_contract
    if contract is None:
        raise SystemExit("adapter does not declare a strict source contract")
    with _exclusive_output_lock(artifact):
        output = _write_assertion(args, artifact, adapter, coverage)
    print(f"operator source assertion written: {output}")


def _write_assertion(args: Any, artifact: Path, adapter: Any, coverage: Mapping[str, Any]) -> Path:
    contract = adapter.source_contract
    permits_operator_manifest = "operator_asserted_official_download" in contract.manifest_kinds
    permits_arcgis_manifest = "arcgis_acquisition" in contract.manifest_kinds
    output = artifact.with_suffix(f"{artifact.suffix}.manifest.json")
    existing_manifest = _read_existing_manifest(output, artifact)
    existing_is_arcgis = bool(
        existing_manifest
        and isinstance(existing_manifest.get("acquisition"), Mapping)
        and isinstance(existing_manifest.get("arcgis"), Mapping)
    )
    if existing_is_arcgis and not permits_arcgis_manifest:
        raise SystemExit("existing ArcGIS manifest is not allowed by the adapter source contract")
    if not existing_is_arcgis and not permits_operator_manifest:
        raise SystemExit("adapter requires an existing checksum-bound ArcGIS acquisition manifest")
    if existing_is_arcgis:
        arcgis = existing_manifest["arcgis"]
        if (
            arcgis.get("feature_count") != args.expected_feature_count
            or arcgis.get("expected_object_id_count") != args.expected_feature_count
        ):
            raise SystemExit(
                "expected feature count does not match the ArcGIS acquisition manifest"
            )
    assertion = build_operator_assertion(
        adapter_key=adapter.adapter_key,
        adapter_version=adapter.adapter_version,
        contract=contract,
        expected_feature_count=args.expected_feature_count,
        asserted_by=args.asserted_by,
        basis=args.basis,
        asserted_at=datetime.now(UTC),
        effective_date=args.effective_date,
        coverage=coverage,
        coverage_complete_reviewed=args.coverage_complete_reviewed,
        coverage_basis=args.coverage_basis,
    )
    manifest = dict(existing_manifest or {})
    manifest["manifest_version"] = manifest.get("manifest_version", "1.0")
    manifest["artifact"] = {
        **(dict(manifest["artifact"]) if isinstance(manifest.get("artifact"), Mapping) else {}),
        "filename": artifact.name,
        "sha256": sha256_file(artifact),
        "byte_size": artifact.stat().st_size,
    }
    manifest["landlens_source_assertion"] = assertion
    _atomic_json(output, manifest)
    return output


def _read_existing_manifest(output: Path, artifact: Path) -> Mapping[str, object] | None:
    if not output.exists():
        return None
    try:
        value = json.loads(output.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SystemExit("existing source manifest is unreadable or invalid JSON") from exc
    if not isinstance(value, Mapping):
        raise SystemExit("existing source manifest must be a JSON object")
    artifact_contract = value.get("artifact")
    if not isinstance(artifact_contract, Mapping):
        raise SystemExit("existing source manifest has no artifact contract")
    if artifact_contract.get("sha256") != sha256_file(artifact):
        raise SystemExit("existing source manifest checksum does not match the artifact")
    if artifact_contract.get("filename") not in {None, artifact.name}:
        raise SystemExit("existing source manifest filename does not match the artifact")
    byte_size = artifact_contract.get("byte_size")
    if byte_size is not None and byte_size != artifact.stat().st_size:
        raise SystemExit("existing source manifest byte size does not match the artifact")
    return value


if __name__ == "__main__":
    main()
