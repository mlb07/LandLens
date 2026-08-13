"""Cross-process PostgreSQL lock contracts for published source consistency.

Spatial-layer writers take the exclusive transaction lock.  Any enrichment or
refresh reader that needs a stable layer/artifact view must take the shared form
in the same transaction before it reads analysis inputs.

Parcel-release writers take an exclusive inventory barrier and then an exclusive
dataset lock. A process materializing a cross-dataset parcel inventory takes the
shared barrier for its transaction. The global lock makes the inventory manifest
stable; the dataset key preserves an explicit same-release serialization contract.
"""

from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy import text

ANALYSIS_LAYER_LOCK_NAMESPACE = "landlens:v2:analysis-layer-inputs:v1"
PARCEL_INVENTORY_LOCK_NAMESPACE = "landlens:v2:parcel-inventory:v1"
PARCEL_DATASET_LOCK_PREFIX = "landlens:v2:parcel-dataset:v1:"


def advisory_lock_key(namespace: str = ANALYSIS_LAYER_LOCK_NAMESPACE) -> int:
    """Return a deterministic signed int64 accepted by PostgreSQL advisory locks."""

    unsigned = int.from_bytes(hashlib.sha256(namespace.encode()).digest()[:8], "big")
    return unsigned - 2**64 if unsigned >= 2**63 else unsigned


async def acquire_analysis_layer_lock(session: Any, *, shared: bool) -> None:
    await _acquire_lock(session, namespace=ANALYSIS_LAYER_LOCK_NAMESPACE, shared=shared)


async def acquire_parcel_ingestion_locks(session: Any, *, dataset_key: str) -> None:
    """Serialize parcel publication globally and for its stable dataset key."""

    normalized_key = dataset_key.strip()
    if not normalized_key:
        raise ValueError("dataset_key must not be empty")
    # Always acquire the broader barrier first so every caller uses one lock order.
    await _acquire_lock(session, namespace=PARCEL_INVENTORY_LOCK_NAMESPACE, shared=False)
    await _acquire_lock(
        session,
        namespace=f"{PARCEL_DATASET_LOCK_PREFIX}{normalized_key}",
        shared=False,
    )


async def acquire_parcel_inventory_lock(session: Any, *, shared: bool) -> None:
    """Join the global parcel inventory reader/writer lock contract."""

    await _acquire_lock(session, namespace=PARCEL_INVENTORY_LOCK_NAMESPACE, shared=shared)


async def _acquire_lock(session: Any, *, namespace: str, shared: bool) -> None:
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    await session.execute(
        text(f"SELECT {function}(:lock_key)"),
        {"lock_key": advisory_lock_key(namespace)},
    )
