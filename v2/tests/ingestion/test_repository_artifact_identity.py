from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest

from landlens_v2.ingestion.adapters import load_county_adapter
from landlens_v2.ingestion.repository import SqlAlchemyIngestionRepository
from landlens_v2.ingestion.sources import describe_artifact
from landlens_v2.ingestion.spatial_config import load_spatial_layer_adapter
from landlens_v2.ingestion.spatial_repository import SqlAlchemySpatialLayerRepository

from .conftest import FIXTURES


class _Result:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value

    def all(self):
        return self.value


class _CoreSession:
    def __init__(self, record):
        self.record = record

    async def execute(self, _statement):
        return _Result(self.record)


class _SpatialSession:
    def __init__(self, record):
        self.record = record

    async def scalar(self, _statement):
        return self.record


def _existing(path, *, effective_date):
    return SimpleNamespace(
        id=uuid4(),
        effective_date=effective_date,
        storage_uri="https://example.gov/release",
        original_filename=path.name,
        byte_size=path.stat().st_size,
        media_type="application/geo+json",
    )


def _county_dataset_metadata(adapter):
    return {
        "name": adapter.dataset.title,
        "publisher": adapter.dataset.publisher,
        "source_url": adapter.dataset.source_url,
        "license_name": adapter.dataset.license,
        "coverage": {
            "country": "US",
            "state": adapter.state_code,
            "county_fips": adapter.county_fips,
            "description": adapter.dataset.coverage_description,
        },
        "update_cadence": adapter.dataset.update_cadence,
        "limitations": "\n".join(adapter.dataset.limitations),
    }


def _spatial_dataset_metadata(adapter):
    return {
        "name": adapter.dataset_name,
        "publisher": adapter.publisher,
        "source_url": adapter.source_url,
        "license_name": adapter.license,
        "coverage": dict(adapter.coverage),
        "update_cadence": adapter.update_cadence,
        "limitations": "\n".join(adapter.limitations),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "repository_factory",
    [
        lambda record: SqlAlchemyIngestionRepository(_CoreSession(record)),
        lambda record: SqlAlchemySpatialLayerRepository(_SpatialSession(record)),
    ],
)
async def test_checksum_reuse_cannot_relabel_same_bytes_with_later_effective_date(
    tmp_path, repository_factory
):
    path = tmp_path / "release.geojson"
    path.write_text('{"type":"FeatureCollection","features":[]}')
    record = _existing(path, effective_date=date(2025, 1, 1))
    artifact = describe_artifact(
        path,
        effective_date=date(2026, 1, 1),
        role="test",
        source_uri="https://example.gov/release",
    )

    with pytest.raises(ValueError, match="conflicting immutable metadata: effective_date"):
        await repository_factory(record).register_artifact(uuid4(), artifact)


@pytest.mark.asyncio
async def test_same_dataset_key_cannot_change_canonical_identifier_namespace(tmp_path):
    adapter = load_county_adapter(FIXTURES / "fort_bend_adapter.json")
    existing = SimpleNamespace(
        id=uuid4(),
        key=adapter.dataset.key,
        adapter_identity=adapter.canonical_identity,
        adapter_identity_fingerprint=adapter.canonical_identity_fingerprint,
        name="Published name",
        publisher="Published publisher",
        source_url="https://example.gov/published",
    )
    raw = json.loads((FIXTURES / "fort_bend_adapter.json").read_text())
    raw["identifier_namespace"] = "changed.property_id"
    changed_path = tmp_path / "changed-namespace.json"
    changed_path.write_text(json.dumps(raw))
    changed = load_county_adapter(changed_path)

    class Session:
        added = []
        flushed = False

        async def execute(self, _statement):
            return _Result(existing)

        def add(self, value):
            self.added.append(value)

        async def flush(self):
            self.flushed = True

    session = Session()

    with pytest.raises(ValueError, match="conflicting immutable county adapter identity"):
        await SqlAlchemyIngestionRepository(session).register_dataset(changed)

    assert session.added == []
    assert session.flushed is False
    assert existing.name == "Published name"
    assert existing.publisher == "Published publisher"
    assert existing.source_url == "https://example.gov/published"


@pytest.mark.asyncio
async def test_legacy_dataset_binds_canonical_adapter_identity_once():
    adapter = load_county_adapter(FIXTURES / "fort_bend_adapter.json")
    existing = SimpleNamespace(
        id=uuid4(),
        key=adapter.dataset.key,
        adapter_identity=None,
        adapter_identity_fingerprint=None,
        **_county_dataset_metadata(adapter),
    )

    class Session:
        values = [existing, []]

        async def execute(self, _statement):
            return _Result(self.values.pop(0))

        def add(self, _value):
            raise AssertionError("existing dataset must be reused")

        async def flush(self):
            return None

    dataset_id = await SqlAlchemyIngestionRepository(Session()).register_dataset(adapter)

    assert dataset_id == existing.id
    assert existing.adapter_identity == adapter.canonical_identity
    assert existing.adapter_identity_fingerprint == adapter.canonical_identity_fingerprint


@pytest.mark.asyncio
async def test_same_county_dataset_key_cannot_relabel_publisher_metadata(tmp_path):
    original = load_county_adapter(FIXTURES / "fort_bend_adapter.json")
    existing = SimpleNamespace(
        id=uuid4(),
        key=original.dataset.key,
        adapter_identity=original.canonical_identity,
        adapter_identity_fingerprint=original.canonical_identity_fingerprint,
        **_county_dataset_metadata(original),
    )
    raw = json.loads((FIXTURES / "fort_bend_adapter.json").read_text())
    raw["publisher"] = "Different Public Agency"
    path = tmp_path / "changed-publisher.json"
    path.write_text(json.dumps(raw))
    changed = load_county_adapter(path)

    class Session:
        flushed = False

        async def execute(self, _statement):
            return _Result(existing)

        def add(self, _value):
            raise AssertionError("existing dataset must not be replaced")

        async def flush(self):
            self.flushed = True

    session = Session()

    with pytest.raises(ValueError, match="conflicting immutable metadata: publisher"):
        await SqlAlchemyIngestionRepository(session).register_dataset(changed)

    assert existing.publisher == original.dataset.publisher
    assert session.flushed is False


@pytest.mark.asyncio
async def test_new_spatial_layer_cannot_relabel_existing_dataset(tmp_path):
    original = load_spatial_layer_adapter(FIXTURES / "spatial_layer_adapter.json")
    existing = SimpleNamespace(
        id=uuid4(),
        key=original.dataset_key,
        adapter_identity=original.dataset_identity,
        adapter_identity_fingerprint=original.dataset_identity_fingerprint,
        **_spatial_dataset_metadata(original),
    )
    raw = json.loads((FIXTURES / "spatial_layer_adapter.json").read_text())
    raw["layer_key"] = "test.constraint.second-layer"
    raw["publisher"] = "Different Spatial Publisher"
    path = tmp_path / "second-layer-conflicting-dataset.json"
    path.write_text(json.dumps(raw))
    changed = load_spatial_layer_adapter(path)

    class Session:
        added = []
        flushed = False

        async def scalar(self, _statement):
            return existing

        def add(self, value):
            self.added.append(value)

        async def flush(self):
            self.flushed = True

    session = Session()

    with pytest.raises(ValueError, match="conflicting immutable spatial dataset identity"):
        await SqlAlchemySpatialLayerRepository(session).register_dataset(changed)

    assert existing.publisher == original.publisher
    assert session.added == []
    assert session.flushed is False


@pytest.mark.asyncio
async def test_new_spatial_layer_can_reuse_exact_dataset_identity(tmp_path):
    original = load_spatial_layer_adapter(FIXTURES / "spatial_layer_adapter.json")
    existing = SimpleNamespace(
        id=uuid4(),
        key=original.dataset_key,
        active=False,
        adapter_identity=original.dataset_identity,
        adapter_identity_fingerprint=original.dataset_identity_fingerprint,
        **_spatial_dataset_metadata(original),
    )
    raw = json.loads((FIXTURES / "spatial_layer_adapter.json").read_text())
    raw["layer_key"] = "test.constraint.second-layer"
    path = tmp_path / "second-layer-same-dataset.json"
    path.write_text(json.dumps(raw))
    second_layer = load_spatial_layer_adapter(path)

    class Session:
        flushed = False

        async def scalar(self, _statement):
            return existing

        def add(self, _value):
            raise AssertionError("exact dataset identity must be reused")

        async def flush(self):
            self.flushed = True

    session = Session()

    dataset_id = await SqlAlchemySpatialLayerRepository(session).register_dataset(second_layer)

    assert dataset_id == existing.id
    assert existing.active is True
    assert session.flushed is True


@pytest.mark.asyncio
async def test_spatial_adapter_cannot_reuse_parcel_dataset_key(tmp_path):
    parcel_adapter = load_county_adapter(FIXTURES / "fort_bend_adapter.json")
    existing = SimpleNamespace(
        id=uuid4(),
        key=parcel_adapter.dataset.key,
        adapter_identity=parcel_adapter.canonical_identity,
        adapter_identity_fingerprint=parcel_adapter.canonical_identity_fingerprint,
        **_county_dataset_metadata(parcel_adapter),
    )
    raw = json.loads((FIXTURES / "spatial_layer_adapter.json").read_text())
    raw["dataset_key"] = parcel_adapter.dataset.key
    path = tmp_path / "spatial-over-parcel-dataset.json"
    path.write_text(json.dumps(raw))
    changed = load_spatial_layer_adapter(path)

    class Session:
        flushed = False

        async def scalar(self, _statement):
            return existing

        def add(self, _value):
            raise AssertionError("parcel dataset must not be replaced")

        async def flush(self):
            self.flushed = True

    session = Session()

    with pytest.raises(ValueError, match="conflicting immutable spatial dataset identity"):
        await SqlAlchemySpatialLayerRepository(session).register_dataset(changed)

    assert existing.publisher == parcel_adapter.dataset.publisher
    assert session.flushed is False


@pytest.mark.asyncio
async def test_legacy_dataset_rejects_changed_namespace_before_binding_identity(tmp_path):
    original = load_county_adapter(FIXTURES / "fort_bend_adapter.json")
    existing = SimpleNamespace(
        id=uuid4(),
        key=original.dataset.key,
        adapter_identity=None,
        adapter_identity_fingerprint=None,
    )
    raw = json.loads((FIXTURES / "fort_bend_adapter.json").read_text())
    raw["identifier_namespace"] = "changed.property_id"
    path = tmp_path / "changed-legacy-namespace.json"
    path.write_text(json.dumps(raw))
    changed = load_county_adapter(path)

    class Session:
        values = [
            existing,
            [(original.identifier_namespace, original.state_code, original.county_fips)],
        ]
        flushed = False

        async def execute(self, _statement):
            return _Result(self.values.pop(0))

        def add(self, _value):
            raise AssertionError("conflicting dataset must not be replaced")

        async def flush(self):
            self.flushed = True

    session = Session()

    with pytest.raises(ValueError, match="no persisted full adapter identity"):
        await SqlAlchemyIngestionRepository(session).register_dataset(changed)

    assert existing.adapter_identity is None
    assert existing.adapter_identity_fingerprint is None
    assert session.flushed is False
