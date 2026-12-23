"""Cross-process PostgreSQL lock contracts for published source consistency.

Spatial-layer writers take the exclusive transaction lock.  Any enrichment or
refresh reader that needs a stable layer/artifact view must take the shared form
in the same transaction before it reads analysis inputs.

Parcel-release writers take an exclusive county inventory barrier and then an
exclusive dataset lock. Readers take shared barriers for exactly the counties
they inspect, sorted by normalized scope when a site spans multiple counties.
The dataset key preserves an explicit same-release serialization contract.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from typing import Any

from sqlalchemy import text

ANALYSIS_LAYER_LOCK_NAMESPACE = "landlens:v2:analysis-layer-inputs:v1"
PARCEL_INVENTORY_SCOPE_LOCK_PREFIX = "landlens:v2:parcel-inventory-scope:v2:"
PARCEL_DATASET_LOCK_PREFIX = "landlens:v2:parcel-dataset:v1:"
PARCEL_REFRESH_LOCK_PREFIX = "landlens:v2:parcel-refresh:v1:"


def advisory_lock_key(namespace: str = ANALYSIS_LAYER_LOCK_NAMESPACE) -> int:
    """Return a deterministic signed int64 accepted by PostgreSQL advisory locks."""

    unsigned = int.from_bytes(hashlib.sha256(namespace.encode()).digest()[:8], "big")
    return unsigned - 2**64 if unsigned >= 2**63 else unsigned


async def acquire_analysis_layer_lock(session: Any, *, shared: bool) -> None:
    await _acquire_lock(session, namespace=ANALYSIS_LAYER_LOCK_NAMESPACE, shared=shared)


def normalized_parcel_scope(state_code: str, county_fips: str) -> tuple[str, str]:
    state = state_code.strip().upper()
    county = county_fips.strip()
    if len(state) != 2 or not state.isalpha():
        raise ValueError("state_code must contain exactly two letters")
    if len(county) != 5 or not county.isdigit():
        raise ValueError("county_fips must contain exactly five digits")
    return state, county


def parcel_inventory_scope_namespace(state_code: str, county_fips: str) -> str:
    state, county = normalized_parcel_scope(state_code, county_fips)
    return f"{PARCEL_INVENTORY_SCOPE_LOCK_PREFIX}{state}:{county}"


async def acquire_parcel_ingestion_locks(
    session: Any, *, dataset_key: str, state_code: str, county_fips: str
) -> None:
    """Serialize one county publication and retain its stable dataset lock."""

    normalized_key = dataset_key.strip()
    if not normalized_key:
        raise ValueError("dataset_key must not be empty")
    # Always acquire the scope barrier before the dataset key so writers and
    # readers share a stable ordering contract.
    await acquire_parcel_inventory_lock(
        session,
        state_code=state_code,
        county_fips=county_fips,
        shared=False,
    )
    await _acquire_lock(
        session,
        namespace=f"{PARCEL_DATASET_LOCK_PREFIX}{normalized_key}",
        shared=False,
    )


async def acquire_parcel_inventory_lock(
    session: Any, *, state_code: str, county_fips: str, shared: bool
) -> None:
    """Join one normalized county inventory reader/writer contract."""

    await _acquire_lock(
        session,
        namespace=parcel_inventory_scope_namespace(state_code, county_fips),
        shared=shared,
    )


async def acquire_parcel_inventory_locks(
    session: Any,
    *,
    scopes: Iterable[tuple[str, str]],
    shared: bool,
) -> tuple[tuple[str, str], ...]:
    """Acquire a deduplicated multi-county set in deterministic order."""

    normalized = tuple(sorted({normalized_parcel_scope(*scope) for scope in scopes}))
    for state_code, county_fips in normalized:
        await acquire_parcel_inventory_lock(
            session,
            state_code=state_code,
            county_fips=county_fips,
            shared=shared,
        )
    return normalized


async def acquire_parcel_refresh_lock(
    session: Any, *, calculation_version: str, state_code: str, county_fips: str
) -> None:
    """Serialize duplicate materializations for one county and version."""

    scope = f"{calculation_version.strip()}:{state_code.strip().upper()}:{county_fips.strip()}"
    await _acquire_lock(session, namespace=f"{PARCEL_REFRESH_LOCK_PREFIX}{scope}", shared=False)


async def _acquire_lock(session: Any, *, namespace: str, shared: bool) -> None:
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    await session.execute(
        text(f"SELECT {function}(:lock_key)"),
        {"lock_key": advisory_lock_key(namespace)},
    )
