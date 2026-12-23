"""CLI for config-driven canonical spatial-layer ingestion."""

from __future__ import annotations

import argparse
import asyncio
from datetime import date
from decimal import Decimal
from pathlib import Path

from .spatial_config import load_spatial_layer_adapter
from .spatial_pipeline import (
    SpatialLayerIngestionFailed,
    SpatialLayerIngestionPipeline,
    SpatialLayerIngestionRequest,
)
from .spatial_repository import SqlAlchemySpatialLayerRepository


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="landlens-ingest-spatial-layer",
        description="Import a configured spatial evidence layer into LandLens V2.",
    )
    parser.add_argument("--adapter", required=True, type=Path)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--effective-date", required=True, type=date.fromisoformat)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--source-uri")
    parser.add_argument("--archive-member")
    parser.add_argument("--source-layer")
    parser.add_argument("--maximum-rejection-rate", type=Decimal, default=Decimal("0"))
    parser.add_argument(
        "--complete-snapshot",
        action="store_true",
        help=(
            "Assert the artifact is a complete replacement snapshot; after a zero-rejection "
            "load, remove current features omitted from it. Off by default."
        ),
    )
    return parser


async def _run(args: argparse.Namespace) -> None:
    from landlens_v2.db.session import get_session_factory

    adapter = load_spatial_layer_adapter(args.adapter)
    async with get_session_factory()() as session:
        try:
            report = await SpatialLayerIngestionPipeline(
                adapter, SqlAlchemySpatialLayerRepository(session)
            ).run(
                SpatialLayerIngestionRequest(
                    path=args.input,
                    effective_date=args.effective_date,
                    source_uri=args.source_uri,
                    archive_member=args.archive_member,
                    source_layer=args.source_layer,
                    maximum_rejection_rate=args.maximum_rejection_rate,
                    complete_snapshot=args.complete_snapshot,
                )
            )
        except SpatialLayerIngestionFailed as exc:
            exc.report.write_json(args.report)
            raise
    report.write_json(args.report)
    print(f"{report.status}: {report.counts['accepted']} features; report={args.report.resolve()}")


def main() -> None:
    asyncio.run(_run(build_parser().parse_args()))


if __name__ == "__main__":
    main()
