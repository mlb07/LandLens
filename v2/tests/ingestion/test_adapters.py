from decimal import Decimal

import pytest

from landlens_v2.ingestion.adapters import load_county_adapter, normalize_source_identifier

from .conftest import ADAPTER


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
        }
    )

    assert adapter.county_fips == "48157"
    assert adapter.identifier_namespace == "fbcad.property_id"
    assert normalized == "0010020000001"
    assert verbatim == "001-002-000-0001"
    assert attributes["appraisal_acres"] == Decimal("12.500")
    assert attributes["market_value"] == Decimal("1200000")
    assert attributes["land_use_code"] == "D1"


@pytest.mark.parametrize(
    ("source", "expected"),
    [("000-001", "000001"), (" ab 12 ", "AB12"), ("123", "123")],
)
def test_identifier_normalization_preserves_leading_zeroes(source, expected):
    assert normalize_source_identifier(source) == expected
