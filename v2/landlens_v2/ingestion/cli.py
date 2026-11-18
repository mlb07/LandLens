"""Command-line entry point for auditable local parcel ingestion."""

from __future__ import annotations

import argparse
import asyncio
from datetime import date
from decimal import Decimal
from pathlib import Path

from .adapters import load_county_adapter
from .pipeline import IngestionPipeline, IngestionRequest
from .repository import SqlAlchemyIngestionRepository


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="landlens-ingest",
        description="Ingest a county parcel release into the LandLens canonical store.",
    )
    parser.add_argument("--adapter", type=Path, required=True, help="County adapter JSON")
    parser.add_argument(
        "--geometry", type=Path, required=True, help="Parcel archive or vector file"
    )
    parser.add_argument("--effective-date", type=date.fromisoformat, required=True)
    parser.add_argument(
        "--report", type=Path, required=True, help="JSON reconciliation report path"
    )
    parser.add_argument("--attributes", type=Path, help="Optional appraisal attribute archive/file")
    parser.add_argument("--geometry-source-uri")
    parser.add_argument("--attributes-source-uri")
    parser.add_argument("--geometry-member", help="File within an archive when it is ambiguous")
    parser.add_argument("--attributes-member", help="File within an archive when it is ambiguous")
    parser.add_argument("--geometry-layer", help="GeoPackage layer name")
    parser.add_argument("--attributes-layer", help="Attribute GeoPackage layer name")
    parser.add_argument(
        "--maximum-rejection-rate",
        type=Decimal,
        default=Decimal("1"),
        help="Fail and roll back when rejected geometry records exceed this fraction (0–1)",
    )
    parser.add_argument(
        "--complete-snapshot",
        action="store_true",
        help=(
            "Assert a complete replacement county release; after a zero-rejection load, "
            "soft-retire active source parcels omitted from it. Off by default."
        ),
    )
    return parser


async def _run(args: argparse.Namespace) -> None:
    from landlens_v2.db.session import get_session_factory

    adapter = load_county_adapter(args.adapter)
    async with get_session_factory()() as session:
        report = await IngestionPipeline(adapter, SqlAlchemyIngestionRepository(session)).run(
            IngestionRequest(
                geometry_path=args.geometry,
                effective_date=args.effective_date,
                geometry_source_uri=args.geometry_source_uri,
                attributes_path=args.attributes,
                attributes_source_uri=args.attributes_source_uri,
                geometry_member=args.geometry_member,
                attributes_member=args.attributes_member,
                geometry_layer=args.geometry_layer,
                attributes_layer=args.attributes_layer,
                maximum_rejection_rate=args.maximum_rejection_rate,
                complete_snapshot=args.complete_snapshot,
            )
        )
    report.write_json(args.report)
    print(f"{report.status}: {report.counts['accepted']} parcels; report={args.report.resolve()}")


def main() -> None:
    asyncio.run(_run(build_parser().parse_args()))


if __name__ == "__main__":
    main()
