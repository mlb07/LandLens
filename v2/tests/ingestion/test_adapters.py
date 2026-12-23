import json
from decimal import Decimal

import pytest

from landlens_v2.ingestion.adapters import (
    AdapterConfigurationError,
    load_county_adapter,
    normalize_source_identifier,
    parse_decimal,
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


@pytest.mark.parametrize("field", ["PropertyNumber", "PROPNUMBER", "Property_N"])
def test_fort_bend_property_number_aliases_have_identical_identity(field):
    adapter = load_county_adapter(ROOT / "config" / "county_adapters" / "fort_bend_tx.json")

    normalized, verbatim = adapter.source_identifier({field: "5910-04-022-0700-907"})

    assert normalized == "5910040220700907"
    assert verbatim == "5910-04-022-0700-907"


def test_fort_bend_property_number_precedes_cad_reference_and_uid():
    adapter = load_county_adapter(ROOT / "config" / "county_adapters" / "fort_bend_tx.json")

    normalized, _verbatim = adapter.source_identifier(
        {"Property_N": "5910-04-022-0700-907", "CAD_Refere": "R100000", "UID": "50090"}
    )

    assert normalized == "5910040220700907"


def test_fort_bend_rejects_disagreeing_property_number_aliases():
    adapter = load_county_adapter(ROOT / "config" / "county_adapters" / "fort_bend_tx.json")
    properties = {
        "PropertyNumber": "9999-99-999-9999-999",
        "Property_N": "5910-04-022-0700-907",
    }

    with pytest.raises(ValueError, match="source identifier aliases disagree"):
        adapter.source_identifier(properties)
    with pytest.raises(ValueError, match="source identifier aliases disagree"):
        adapter.attribute_join_identifier(properties)


@pytest.mark.parametrize(
    "properties",
    [
        {"CADReferenceNumber": "R100000", "UID": "50090"},
        {"PropertyNumber": " ", "PROPNUMBER": None, "Property_N": "", "UID": "50090"},
    ],
)
def test_fort_bend_rejects_cad_reference_and_uid_as_identity(properties):
    adapter = load_county_adapter(ROOT / "config" / "county_adapters" / "fort_bend_tx.json")

    with pytest.raises(ValueError, match="no configured source identifier field has a value"):
        adapter.source_identifier(properties)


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


def test_fort_bend_adapter_maps_current_certified_shapefile_field_names():
    adapter = load_county_adapter(ROOT / "config" / "county_adapters" / "fort_bend_tx.json")

    assert set(adapter.source_contract.required_fields) == {
        "Property_N",
        "Land_Size1",
        "Total_Valu",
        "Land_Value",
        "Improvemen",
    }
    assert set(adapter.source_contract.required_nonblank_fields) == set(
        adapter.source_contract.required_fields
    )
    assert set(adapter.source_contract.required_numeric_fields) == {
        "Land_Size1",
        "Total_Valu",
        "Land_Value",
        "Improvemen",
    }
    assert set(adapter.source_contract.required_nonnegative_fields) == set(
        adapter.source_contract.required_numeric_fields
    )

    attributes = adapter.canonical_attributes(
        {
            "Land_Size1": 0.1972,
            "Land_State": "A1",
            "Total_Valu": 208500,
            "Land_Value": 29900,
            "Improvemen": 178600,
        }
    )

    assert attributes["appraisal_acres"] == Decimal("0.1972")
    assert attributes["land_use_code"] == "A1"
    assert attributes["market_value"] == Decimal("208500")
    assert attributes["land_value"] == Decimal("29900")
    assert attributes["improvement_value"] == Decimal("178600")
    # The 2026 certified release contains one valid, non-empty 0.000042-acre
    # mapped remnant. Retain a positive floor without rejecting that official
    # parcel or permitting empty/zero-area geometry.
    assert adapter.minimum_geometry_area_acres == Decimal("0.000001")
    assert len(adapter.interpretation_fingerprint) == 64


def test_fort_bend_rejects_conflicting_numeric_fact_aliases():
    adapter = load_county_adapter(ROOT / "config" / "county_adapters" / "fort_bend_tx.json")

    with pytest.raises(ValueError, match="aliases for market_value disagree"):
        adapter.canonical_attributes({"Total_Valu": 208500, "TotalValue": 999})


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity", Decimal("NaN")])
def test_decimal_parser_rejects_nonfinite_values(value):
    assert parse_decimal(value) is None


@pytest.mark.parametrize("value", ["-1", Decimal("-0.01")])
def test_canonical_parcel_numeric_facts_reject_negative_values(value):
    adapter = load_county_adapter(ROOT / "config" / "county_adapters" / "fort_bend_tx.json")

    with pytest.raises(ValueError, match="cannot be negative"):
        adapter.canonical_attributes({"TotalValue": value})


def test_fort_bend_adapter_retains_only_reviewed_nonownership_certified_fields():
    adapter = load_county_adapter(ROOT / "config" / "county_adapters" / "fort_bend_tx.json")

    safe = adapter.safe_source_attributes(
        {
            "Property_N": "5910-04-022-0700-907",
            "Land_Size1": 0.1972,
            "Total_Valu": 208500,
            "Land_Value": 29900,
            "Improvemen": 178600,
            "OwnerName": "PRIVATE",
            "OWNER_ADDRESS": "PRIVATE",
            "MailingAddress": "PRIVATE",
            "TaxpayerName": "PRIVATE",
            "UnreviewedCertifiedColumn": "NOT APPROVED",
        }
    )

    assert safe == {
        "Property_N": "5910-04-022-0700-907",
        "Land_Size1": 0.1972,
        "Total_Valu": 208500,
        "Land_Value": 29900,
        "Improvemen": 178600,
    }


def test_interpretation_fingerprint_changes_when_fact_parsing_rules_change(tmp_path):
    source = ROOT / "config" / "county_adapters" / "fort_bend_tx.json"
    original = load_county_adapter(source)
    raw = json.loads(source.read_text())
    raw["adapter_version"] = "future-parser"
    raw["field_aliases"]["market_value"] = ["DifferentVerifiedAlias"]
    changed_path = tmp_path / "changed-parser.json"
    changed_path.write_text(json.dumps(raw))
    changed = load_county_adapter(changed_path)

    assert changed.canonical_identity_fingerprint == original.canonical_identity_fingerprint
    assert changed.interpretation_fingerprint != original.interpretation_fingerprint
