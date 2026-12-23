import hashlib
from datetime import date
from pathlib import Path
from zipfile import ZipFile

import pytest

from landlens_v2.ingestion.sources import SourceReadError, describe_artifact, prepare_source


def test_artifact_sha256_is_computed_from_original_bytes(tmp_path: Path):
    source = tmp_path / "parcels.geojson"
    source.write_bytes(b'{"type":"FeatureCollection","features":[]}')

    artifact = describe_artifact(source, effective_date=date(2025, 1, 1), role="parcel_geometry")

    assert artifact.sha256 == hashlib.sha256(source.read_bytes()).hexdigest()
    assert artifact.byte_size == len(source.read_bytes())


def test_zip_extraction_rejects_path_traversal(tmp_path: Path):
    source = tmp_path / "hostile.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr("../outside.geojson", "{}")
    artifact = describe_artifact(source, effective_date=date(2025, 1, 1), role="parcel_geometry")

    with pytest.raises(SourceReadError, match="unsafe ZIP"):
        prepare_source(artifact, allowed_suffixes=(".geojson",))
