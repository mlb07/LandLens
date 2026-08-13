import json
from decimal import Decimal

import pytest

from landlens_v2.ingestion.adapters import (
    AdapterConfigurationError,
    load_county_adapter,
    normalize_source_identifier,
)

from .conftest import ADAPTER, ROOT


def test_official_fbcad_fields_map_without_becoming_canonical_identity():
    adapter = load_county_adapter(ADAPTER)

    normalized, verbatim = adapter.source_identifier(
        {"PropertyNumber": " 001-002-000-0001 ", "UID": "fallback"}
    )
    attributes = adapter.canonical_attributes(
        {
            "LandSizeAC": "12.500",
            "Situs": "100 TEST FARM RD",
            "Legal": "TRACT A",
            "LandStateCode": "D1",
            "TotalValue": "$1,200,000",
            "LandValue": "700000",
            "ImprovementValue": "500000",
        }
    )

    assert adapter.county_fips == "48157"
    assert adapter.identifier_namespace == "fbcad.property_id"
    assert normalized == "0010020000001"
    assert verbatim == "001-002-000-0001"
    assert attributes["appraisal_acres"] == Decimal("12.500")
    assert attributes["market_value"] == Decimal("1200000")
    assert attributes["land_value"] == Decimal("700000")
    assert attributes["improvement_value"] == Decimal("500000")
    assert attributes["building_count"] is None
    assert attributes["agricultural_exemption"] is None
    assert attributes["land_use_code"] == "D1"


@pytest.mark.parametrize(
    ("source", "expected"),
    [("000-001", "000001"), (" ab 12 ", "AB12"), ("123", "123")],
)
def test_identifier_normalization_preserves_leading_zeroes(source, expected):
    assert normalize_source_identifier(source) == expected


def test_every_available_catalog_adapter_loads_and_matches_geography():
    import json

    catalog = json.loads((ROOT / "config" / "adapter_catalog.json").read_text())
    county_entries = catalog["counties"]

    assert {entry["county_fips"] for entry in county_entries} == {
        "48039",
        "48157",
        "48201",
        "48339",
        "48473",
    }
    for entry in county_entries:
        if entry["status"] == "adapter_available":
            adapter = load_county_adapter(ROOT / "config" / entry["adapter_path"])
            assert adapter.county_fips == entry["county_fips"]
            assert adapter.state_code == entry["state_code"]
        else:
            assert entry["adapter_path"] is None
            assert entry["blocker"]


def test_harris_adapter_uses_verified_hcad_fields_without_owner_aliases():
    adapter = load_county_adapter(ROOT / "config" / "county_adapters" / "harris_tx.json")

    normalized, _verbatim = adapter.source_identifier({"HCAD_NUM": "012-345-678-9012"})
    attributes = adapter.canonical_attributes(
        {
            "Acreage": "50.25",
            "legal_dscr_1": "TRACT 1",
            "state_class": "D1",
            "total_market_val": "1000000",
            "land_value": "600000",
            "impr_value": "400000",
        }
    )

    assert normalized == "0123456789012"
    assert attributes["appraisal_acres"] == Decimal("50.25")
    assert attributes["land_use_code"] == "D1"
    assert attributes["land_value"] == Decimal("600000")
    assert attributes["improvement_value"] == Decimal("400000")
    assert attributes["building_count"] is None
    assert attributes["agricultural_exemption"] is None
    assert all(
        "owner" not in alias.lower()
        for aliases in adapter.field_aliases.values()
        for alias in aliases
    )


def test_parcel_source_audit_attributes_exclude_owner_and_mailing_fields():
    adapter = load_county_adapter(ADAPTER)

    safe = adapter.safe_source_attributes(
        {
            "PropertyNumber": "123",
            "LandValue": 100,
            "owner_name": "PRIVATE",
            "MAIL_ADDR_1": "PRIVATE",
            "care_of": "PRIVATE",
            "unexpected_field": "NOT APPROVED",
        }
    )

    assert safe == {"PropertyNumber": "123", "LandValue": 100}


@pytest.mark.parametrize(
    "field",
    ["MailingAddress", "mailing_address", "TaxpayerName", "ASSESSEE", "Grantee"],
)
def test_county_adapter_rejects_sensitive_alias_variants(tmp_path, field):
    raw = json.loads(ADAPTER.read_text())
    raw["field_aliases"]["situs_address"].append(field)
    config = tmp_path / "unsafe-adapter.json"
    config.write_text(json.dumps(raw))

    with pytest.raises(AdapterConfigurationError, match="ownership, taxpayer, and mailing"):
        load_county_adapter(config)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"state_code": "Texas"}, "two-letter"),
        ({"source_url": "http://example.gov/parcels"}, "HTTPS"),
        ({"source_url": "https://user:secret@example.gov/parcels"}, "credentials"),
        ({"identifier_fields": "PROPERTY_ID"}, "unique string array"),
        ({"output_crs": "EPSG:3857"}, "exactly EPSG:4326"),
        ({"area_crs": "EPSG:4326"}, "projected CRS"),
        ({"acre_square_units": 1}, "inconsistent"),
        ({"adapter_typo": True}, "unsupported keys"),
    ],
)
def test_county_adapter_rejects_invalid_runtime_contract(tmp_path, change, message):
    raw = json.loads(ADAPTER.read_text())
    raw.update(change)
    config = tmp_path / "invalid-adapter.json"
    config.write_text(json.dumps(raw))

    with pytest.raises(AdapterConfigurationError, match=message):
        load_county_adapter(config)


def test_every_shipped_county_adapter_declares_strict_source_and_geography_contract():
    for name in ("fort_bend_tx.json", "harris_tx.json"):
        adapter = load_county_adapter(ROOT / "config" / "county_adapters" / name)
        assert adapter.source_contract is not None
        assert adapter.source_contract.manifest_required is True
        assert adapter.source_contract.geography.county_fips == adapter.county_fips
        assert adapter.source_contract.geography.state_code == adapter.state_code
