from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from threading import Event, Lock

import pytest

from landlens_v2.ingestion.acquisition import (
    ArcGisAcquirer,
    ArcGisAcquisitionError,
    ArcGisAcquisitionRequest,
    Response,
    TransientNetworkError,
)


def _metadata(*, fields=None):
    return {
        "name": "Official parcels",
        "type": "Feature Layer",
        "geometryType": "esriGeometryPolygon",
        "capabilities": "Map,Query",
        "supportedQueryFormats": "JSON, geoJSON, PBF",
        "maxRecordCount": 2,
        "fields": fields
        or [
            {"name": "OBJECTID", "type": "esriFieldTypeOID"},
            {"name": "ACCOUNT", "type": "esriFieldTypeString"},
            {"name": "ACRES", "type": "esriFieldTypeDouble"},
        ],
    }


def _ids(*object_ids):
    return {"objectIdFieldName": "OBJECTID", "objectIds": list(object_ids)}


def _page(*object_ids):
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"OBJECTID": object_id, "ACCOUNT": f"A{object_id}"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]],
                },
            }
            for object_id in object_ids
        ],
    }


class QueueTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params, timeout_seconds):
        self.calls.append((url, dict(params), timeout_seconds))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, Response):
            return response
        return Response(200, json.dumps(response).encode())


class BlockingFirstCallTransport(QueueTransport):
    def __init__(self, responses, entered: Event, release: Event):
        super().__init__(responses)
        self.entered = entered
        self.release = release
        self._first_call = True

    def get(self, url, params, timeout_seconds):
        if self._first_call:
            self._first_call = False
            self.entered.set()
            if not self.release.wait(timeout=5):
                raise AssertionError("test did not release blocked acquisition")
        return super().get(url, params, timeout_seconds)


class SignalingTransport(QueueTransport):
    def __init__(self, responses, called: Event):
        super().__init__(responses)
        self.called = called

    def get(self, url, params, timeout_seconds):
        self.called.set()
        return super().get(url, params, timeout_seconds)


def _request(tmp_path: Path, **changes):
    values = {
        "layer_url": "https://gis.example.gov/arcgis/rest/services/Parcels/MapServer/0",
        "output_path": tmp_path / "parcels.geojson",
        "effective_date": date(2026, 1, 1),
        "out_fields": ("OBJECTID", "ACCOUNT"),
    }
    values.update(changes)
    return ArcGisAcquisitionRequest(**values)


def test_acquisition_pages_in_stable_order_and_writes_manifest(tmp_path):
    transport = QueueTransport(
        [_metadata(), _ids(3, 1, 2), _page(2, 1), _page(3), _ids(1, 2, 3), _metadata()]
    )

    result = ArcGisAcquirer(transport, sleep=lambda _: None).acquire(_request(tmp_path))

    payload = json.loads(result.output_path.read_text())
    manifest = json.loads(result.manifest_path.read_text())
    assert [feature["properties"]["OBJECTID"] for feature in payload["features"]] == [1, 2, 3]
    assert payload["landlens_acquisition"]["effective_date"] == "2026-01-01"
    assert result.feature_count == 3
    assert result.pages == 2
    assert result.sha256 == hashlib.sha256(result.output_path.read_bytes()).hexdigest()
    assert manifest["artifact"]["sha256"] == result.sha256
    assert manifest["arcgis"]["expected_object_id_count"] == 3
    assert manifest["arcgis"]["complete"] is True
    assert transport.calls[1][1]["returnIdsOnly"] == "true"
    query_calls = transport.calls[2:4]
    assert [call[1]["objectIds"] for call in query_calls] == ["1,2", "3"]
    assert all(call[1]["outSR"] == "4326" for call in query_calls)


def test_retry_is_bounded_for_transient_http_status(tmp_path):
    transport = QueueTransport(
        [
            Response(503, b"unavailable"),
            Response(429, b"busy"),
            _metadata(),
            _ids(),
            _ids(),
            _metadata(),
        ]
    )
    sleeps = []

    result = ArcGisAcquirer(transport, sleep=sleeps.append).acquire(
        _request(tmp_path, maximum_retries=2)
    )

    assert result.feature_count == 0
    assert len(sleeps) == 2
    assert len(transport.calls) == 6


def test_connection_failures_retry_only_to_configured_limit(tmp_path):
    transport = QueueTransport([TransientNetworkError("timeout"), TransientNetworkError("timeout")])
    request = _request(tmp_path, maximum_retries=1)

    with pytest.raises(TransientNetworkError, match="timeout"):
        ArcGisAcquirer(transport, sleep=lambda _: None).acquire(request)

    assert len(transport.calls) == 2
    assert not request.output_path.exists()


@pytest.mark.parametrize(
    ("metadata", "message"),
    [
        ({**_metadata(), "geometryType": "esriGeometryPoint"}, "does not match expected"),
        (_metadata(fields=[{"name": "ACCOUNT", "type": "esriFieldTypeString"}]), "object ID"),
        (_metadata(), "requested fields are missing"),
    ],
)
def test_layer_schema_errors_leave_no_partial_artifact(tmp_path, metadata, message):
    fields = ("OBJECTID", "MISSING") if message == "requested fields are missing" else ("ACCOUNT",)
    transport = QueueTransport([metadata])
    request = _request(tmp_path, out_fields=fields)

    with pytest.raises(ArcGisAcquisitionError, match=message):
        ArcGisAcquirer(transport).acquire(request)

    assert not request.output_path.exists()
    assert not request.output_path.with_name(f".{request.output_path.name}.part").exists()


@pytest.mark.parametrize(
    ("expected", "arcgis_type"),
    [
        (("point",), "esriGeometryPoint"),
        (("multipoint",), "esriGeometryMultipoint"),
        (("polyline",), "esriGeometryPolyline"),
        (("polygon",), "esriGeometryPolygon"),
    ],
)
def test_acquisition_accepts_explicit_safe_geometry_types(tmp_path, expected, arcgis_type):
    metadata = {**_metadata(), "geometryType": arcgis_type}
    transport = QueueTransport([metadata, _ids(), _ids(), metadata])

    result = ArcGisAcquirer(transport).acquire(_request(tmp_path, expected_geometry_types=expected))

    assert result.feature_count == 0
    manifest = json.loads(result.manifest_path.read_text())
    assert manifest["acquisition"]["expected_geometry_types"] == list(expected)


def test_acquisition_rejects_unrecognized_expected_geometry_before_network(tmp_path):
    with pytest.raises(ValueError, match="unsupported values"):
        _request(tmp_path, expected_geometry_types=("raster",))


def test_short_batch_with_transfer_limit_fails_atomically(tmp_path):
    short = _page(1)
    short["exceededTransferLimit"] = True
    transport = QueueTransport([_metadata(), _ids(1, 2), short])
    request = _request(tmp_path)

    with pytest.raises(ArcGisAcquisitionError, match="transfer limit"):
        ArcGisAcquirer(transport).acquire(request)

    assert not request.output_path.exists()


def test_missing_object_id_from_batch_fails_atomically(tmp_path):
    transport = QueueTransport([_metadata(), _ids(1, 2), _page(1)])
    request = _request(tmp_path)

    with pytest.raises(ArcGisAcquisitionError, match="incomplete"):
        ArcGisAcquirer(transport).acquire(request)

    assert not request.output_path.exists()


def test_inventory_mutation_during_download_fails_atomically(tmp_path):
    transport = QueueTransport([_metadata(), _ids(1, 2), _page(1, 2), _ids(1, 2, 3)])
    request = _request(tmp_path)

    with pytest.raises(ArcGisAcquisitionError, match="inventory changed"):
        ArcGisAcquirer(transport).acquire(request)

    assert not request.output_path.exists()


def test_edit_timestamp_mutation_during_download_fails_atomically(tmp_path):
    initial = {**_metadata(), "editingInfo": {"lastEditDate": 100}}
    final = {**_metadata(), "editingInfo": {"lastEditDate": 101}}
    transport = QueueTransport([initial, _ids(1), _page(1), _ids(1), final])
    request = _request(tmp_path)

    with pytest.raises(ArcGisAcquisitionError, match="edit timestamp changed"):
        ArcGisAcquirer(transport).acquire(request)

    assert not request.output_path.exists()


def test_duplicate_object_id_inventory_fails_before_artifact(tmp_path):
    transport = QueueTransport([_metadata(), _ids(1, 1)])
    request = _request(tmp_path)

    with pytest.raises(ArcGisAcquisitionError, match="inventory contains duplicates"):
        ArcGisAcquirer(transport).acquire(request)

    assert not request.output_path.exists()


@pytest.mark.parametrize(
    ("metadata_change", "message"),
    [
        ({"capabilities": "Map"}, "Query capability"),
        ({"supportedQueryFormats": "JSON, PBF"}, "GeoJSON query support"),
    ],
)
def test_unsupported_query_capabilities_fail_before_data_request(
    tmp_path, metadata_change, message
):
    metadata = {**_metadata(), **metadata_change}
    transport = QueueTransport([metadata])

    with pytest.raises(ArcGisAcquisitionError, match=message):
        ArcGisAcquirer(transport).acquire(_request(tmp_path))

    assert len(transport.calls) == 1


@pytest.mark.parametrize(
    "field",
    [
        "owner_name",
        "MAIL_ADDR_1",
        "care_of",
        "MailingAddress",
        "mailing_address",
        "TaxpayerName",
        "Grantee",
        "ASSESSEE",
        "grantor_name",
        "occupant_name",
    ],
)
def test_ownership_and_mailing_fields_are_rejected_before_network(tmp_path, field):
    with pytest.raises(ValueError, match="ownership and mailing"):
        _request(tmp_path, out_fields=("OBJECTID", field))


def test_layer_url_must_be_https_numeric_arcgis_layer(tmp_path):
    with pytest.raises(ValueError, match="HTTPS"):
        _request(
            tmp_path,
            layer_url="http://gis.example.gov/arcgis/rest/services/Parcels/MapServer/0",
        )
    with pytest.raises(ValueError, match="numeric layer ID"):
        _request(
            tmp_path,
            layer_url="https://gis.example.gov/arcgis/rest/services/Parcels/MapServer",
        )


@pytest.mark.parametrize(
    ("layer_url", "message"),
    [
        (
            "https://user:secret@gis.example.gov/arcgis/rest/services/Parcels/MapServer/0",
            "embedded credentials",
        ),
        (
            "https://gis.example.gov:8443/arcgis/rest/services/Parcels/MapServer/0",
            "default HTTPS port",
        ),
    ],
)
def test_layer_url_rejects_credentials_and_nondefault_ports(tmp_path, layer_url, message):
    with pytest.raises(ValueError, match=message):
        _request(tmp_path, layer_url=layer_url)


def test_source_url_uses_same_safe_url_contract(tmp_path):
    with pytest.raises(ValueError, match="embedded credentials"):
        _request(tmp_path, source_url="https://user:secret@example.gov/source")


def test_wildcard_fields_are_prohibited_before_network(tmp_path):
    with pytest.raises(ValueError, match="wildcard"):
        _request(tmp_path, out_fields=("*",))


def test_manifest_write_failure_removes_artifact_and_partial_manifest(tmp_path, monkeypatch):
    import landlens_v2.ingestion.acquisition as acquisition

    transport = QueueTransport([_metadata(), _ids(), _ids(), _metadata()])
    request = _request(tmp_path)
    original_atomic_json = acquisition._atomic_json

    def broken_manifest(path, payload):
        path.with_name(f".{path.name}.part").write_text("partial")
        raise OSError("disk full")

    monkeypatch.setattr(acquisition, "_atomic_json", broken_manifest)
    with pytest.raises(OSError, match="disk full"):
        ArcGisAcquirer(transport).acquire(request)
    monkeypatch.setattr(acquisition, "_atomic_json", original_atomic_json)

    manifest = request.output_path.with_suffix(f"{request.output_path.suffix}.manifest.json")
    assert not request.output_path.exists()
    assert not manifest.exists()
    assert not manifest.with_name(f".{manifest.name}.part").exists()


def test_failed_replacement_preserves_prior_published_artifact_manifest_pair(tmp_path, monkeypatch):
    import landlens_v2.ingestion.acquisition as acquisition

    request = _request(tmp_path)
    first_transport = QueueTransport([_metadata(), _ids(1), _page(1), _ids(1), _metadata()])
    first = ArcGisAcquirer(first_transport).acquire(request)
    original_artifact = first.output_path.read_bytes()
    original_manifest = first.manifest_path.read_bytes()
    original_atomic_json = acquisition._atomic_json

    def broken_manifest(path, payload):
        path.with_name(f".{path.name}.part").write_text("partial")
        raise OSError("disk full")

    monkeypatch.setattr(acquisition, "_atomic_json", broken_manifest)
    second_transport = QueueTransport([_metadata(), _ids(2), _page(2), _ids(2), _metadata()])
    with pytest.raises(OSError, match="disk full"):
        ArcGisAcquirer(second_transport).acquire(request)
    monkeypatch.setattr(acquisition, "_atomic_json", original_atomic_json)

    assert request.output_path.read_bytes() == original_artifact
    assert first.manifest_path.read_bytes() == original_manifest
    assert not list(tmp_path.glob(".*.next*"))
    assert not list(tmp_path.glob(".*.backup"))


def test_pair_install_rolls_back_when_second_swap_fails(tmp_path):
    from landlens_v2.ingestion.acquisition import _install_artifact_pair

    artifact = tmp_path / "release.geojson"
    manifest = tmp_path / "release.geojson.manifest.json"
    artifact.write_text("old artifact")
    manifest.write_text("old manifest")
    staged_artifact = tmp_path / ".release.geojson.part"
    staged_artifact.write_text("new artifact")
    missing_staged_manifest = tmp_path / ".missing-manifest.next"

    with pytest.raises(FileNotFoundError):
        _install_artifact_pair(
            staged_artifact=staged_artifact,
            staged_manifest=missing_staged_manifest,
            artifact=artifact,
            manifest=manifest,
        )

    assert artifact.read_text() == "old artifact"
    assert manifest.read_text() == "old manifest"
    assert not list(tmp_path.glob(".*.backup"))


def test_pair_install_rejects_checksum_mismatch_before_replacing_prior_pair(tmp_path):
    from landlens_v2.ingestion.acquisition import _install_artifact_pair

    artifact = tmp_path / "release.geojson"
    manifest = tmp_path / "release.geojson.manifest.json"
    artifact.write_text("old artifact")
    manifest.write_text("old manifest")
    staged_artifact = tmp_path / ".release.unique.part"
    staged_artifact.write_text("new artifact")
    staged_manifest = tmp_path / ".release-manifest.unique.next"
    staged_manifest.write_text(
        json.dumps(
            {
                "artifact": {
                    "filename": artifact.name,
                    "sha256": "0" * 64,
                    "byte_size": staged_artifact.stat().st_size,
                }
            }
        )
    )

    with pytest.raises(ArcGisAcquisitionError, match="checksum"):
        _install_artifact_pair(
            staged_artifact=staged_artifact,
            staged_manifest=staged_manifest,
            artifact=artifact,
            manifest=manifest,
        )

    assert artifact.read_text() == "old artifact"
    assert manifest.read_text() == "old manifest"


def test_pair_install_rolls_back_if_post_publication_verification_fails(tmp_path, monkeypatch):
    import landlens_v2.ingestion.acquisition as acquisition

    artifact = tmp_path / "release.geojson"
    manifest = tmp_path / "release.geojson.manifest.json"
    artifact.write_text("old artifact")
    manifest.write_text("old manifest")
    staged_artifact = tmp_path / ".release.unique.part"
    staged_artifact.write_text("new artifact")
    staged_manifest = tmp_path / ".release-manifest.unique.next"
    staged_manifest.write_text(
        json.dumps(
            {
                "artifact": {
                    "filename": artifact.name,
                    "sha256": hashlib.sha256(staged_artifact.read_bytes()).hexdigest(),
                    "byte_size": staged_artifact.stat().st_size,
                }
            }
        )
    )
    original_verify = acquisition._verify_artifact_pair
    calls = 0

    def fail_second_verification(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ArcGisAcquisitionError("post-publication checksum verification failed")
        return original_verify(*args, **kwargs)

    monkeypatch.setattr(acquisition, "_verify_artifact_pair", fail_second_verification)

    with pytest.raises(ArcGisAcquisitionError, match="post-publication checksum"):
        acquisition._install_artifact_pair(
            staged_artifact=staged_artifact,
            staged_manifest=staged_manifest,
            artifact=artifact,
            manifest=manifest,
        )

    assert artifact.read_text() == "old artifact"
    assert manifest.read_text() == "old manifest"
    assert not list(tmp_path.glob(".*.backup"))


def test_same_output_acquisitions_are_serialized_and_publish_consistent_unique_pairs(
    tmp_path, monkeypatch
):
    import landlens_v2.ingestion.acquisition as acquisition

    first_entered = Event()
    release_first = Event()
    second_network_called = Event()
    first_transport = BlockingFirstCallTransport(
        [_metadata(), _ids(1), _page(1), _ids(1), _metadata()],
        first_entered,
        release_first,
    )
    second_transport = SignalingTransport(
        [_metadata(), _ids(2), _page(2), _ids(2), _metadata()],
        second_network_called,
    )
    staged_names: list[tuple[str, str]] = []
    staged_names_lock = Lock()
    original_install = acquisition._install_artifact_pair

    def record_install_paths(**kwargs):
        with staged_names_lock:
            staged_names.append((kwargs["staged_artifact"].name, kwargs["staged_manifest"].name))
        return original_install(**kwargs)

    monkeypatch.setattr(acquisition, "_install_artifact_pair", record_install_paths)
    request = _request(tmp_path)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first_future = executor.submit(ArcGisAcquirer(first_transport).acquire, request)
        assert first_entered.wait(timeout=2)
        second_future = executor.submit(ArcGisAcquirer(second_transport).acquire, request)
        try:
            assert not second_network_called.wait(timeout=0.2)
        finally:
            release_first.set()
        first_result = first_future.result(timeout=5)
        second_result = second_future.result(timeout=5)

    assert second_network_called.is_set()
    assert first_result.sha256 != second_result.sha256
    assert len(staged_names) == 2
    assert len({name for pair in staged_names for name in pair}) == 4
    artifact_bytes = request.output_path.read_bytes()
    manifest_payload = json.loads(second_result.manifest_path.read_text())
    assert json.loads(artifact_bytes)["features"][0]["properties"]["OBJECTID"] == 2
    assert manifest_payload["artifact"]["sha256"] == hashlib.sha256(artifact_bytes).hexdigest()
    assert manifest_payload["artifact"]["byte_size"] == len(artifact_bytes)
    assert not list(tmp_path.glob(".*.part"))
    assert not list(tmp_path.glob(".*.next"))
    assert not list(tmp_path.glob(".*.backup"))
