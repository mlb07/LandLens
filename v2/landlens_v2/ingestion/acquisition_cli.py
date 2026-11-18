"""CLI for downloading a bounded ArcGIS layer to an auditable local artifact."""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

from .acquisition import ArcGisAcquirer, ArcGisAcquisitionRequest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="landlens-acquire-arcgis",
        description="Page an authoritative ArcGIS feature layer into local GeoJSON.",
    )
    parser.add_argument("--layer-url", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--effective-date", required=True, type=date.fromisoformat)
    parser.add_argument("--out-field", required=True, action="append", dest="out_fields")
    parser.add_argument("--where", default="1=1")
    parser.add_argument("--page-size", type=int)
    parser.add_argument("--timeout-seconds", type=float, default=30.0)
    parser.add_argument("--maximum-retries", type=int, default=3)
    parser.add_argument("--source-url")
    parser.add_argument(
        "--geometry-type",
        action="append",
        dest="geometry_types",
        choices=("point", "multipoint", "polyline", "polygon"),
        help="Expected ArcGIS geometry type; repeat to allow more than one (default: polygon).",
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    result = ArcGisAcquirer().acquire(
        ArcGisAcquisitionRequest(
            layer_url=args.layer_url,
            output_path=args.output,
            effective_date=args.effective_date,
            out_fields=tuple(args.out_fields),
            where=args.where,
            page_size=args.page_size,
            timeout_seconds=args.timeout_seconds,
            maximum_retries=args.maximum_retries,
            source_url=args.source_url,
            expected_geometry_types=tuple(args.geometry_types or ("polygon",)),
        )
    )
    print(
        f"acquired {result.feature_count} features; sha256={result.sha256}; "
        f"artifact={result.output_path}; manifest={result.manifest_path}"
    )


if __name__ == "__main__":
    main()
