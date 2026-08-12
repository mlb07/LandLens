from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from landlens_v2.api import auth, repository
from landlens_v2.api.errors import ForbiddenError, NotFoundError
from landlens_v2.api.main import create_app
from landlens_v2.db.models import WorkspaceMember
from landlens_v2.db.session import Settings


@pytest.mark.asyncio
async def test_workspace_routes_refuse_anonymous_requests() -> None:
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    workspace_id = uuid.uuid4()
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"/api/v2/workspaces/{workspace_id}/sites")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Trusted-Header"


@pytest.mark.asyncio
async def test_unconfigured_identity_header_is_ignored() -> None:
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    workspace_id = uuid.uuid4()
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(
            f"/api/v2/workspaces/{workspace_id}/sites",
            headers={"x-landlens-user-subject": "spoofed-user"},
        )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_configured_trusted_identity_reaches_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        auth,
        "get_settings",
        lambda: Settings(trusted_identity_header="x-trusted-subject"),
    )
    list_sites = AsyncMock(return_value=[])
    monkeypatch.setattr(repository, "list_sites", list_sites)
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    workspace_id = uuid.uuid4()
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(
            f"/api/v2/workspaces/{workspace_id}/sites",
            headers={"x-trusted-subject": "auth0|user-123"},
        )
    assert response.status_code == 200
    list_sites.assert_awaited_once()
    assert list_sites.await_args.args[-1] == "auth0|user-123"


@pytest.mark.asyncio
async def test_non_member_cannot_discover_workspace() -> None:
    session = AsyncMock()
    session.get.return_value = None
    with pytest.raises(NotFoundError, match="Workspace not found"):
        await repository.require_workspace_access(
            session,
            uuid.uuid4(),
            "auth0|outsider",
            repository.READ_ROLES,
        )


@pytest.mark.asyncio
async def test_viewer_cannot_mutate_workspace() -> None:
    session = AsyncMock()
    membership = MagicMock(spec=WorkspaceMember)
    membership.role = "viewer"
    session.get.return_value = membership
    with pytest.raises(ForbiddenError, match="does not permit"):
        await repository.require_workspace_access(
            session,
            uuid.uuid4(),
            "auth0|viewer",
            repository.WRITE_ROLES,
        )


@pytest.mark.asyncio
async def test_public_search_query_does_not_join_ownership() -> None:
    result = MagicMock()
    result.all.return_value = []
    session = AsyncMock()
    session.execute.return_value = result
    await repository.search_parcels(
        session,
        query="R12345",
        state_code=None,
        county_fips=None,
        limit=20,
        offset=0,
        include_owner_search=False,
    )
    sql = str(session.execute.await_args.args[0])
    assert "parcel_ownership" not in sql


@pytest.mark.asyncio
async def test_authenticated_search_can_match_owner_names() -> None:
    result = MagicMock()
    result.all.return_value = []
    session = AsyncMock()
    session.execute.return_value = result
    await repository.search_parcels(
        session,
        query="EXAMPLE LAND LLC",
        state_code=None,
        county_fips=None,
        limit=20,
        offset=0,
        include_owner_search=True,
    )
    sql = str(session.execute.await_args.args[0])
    assert "parcel_ownership" in sql
    assert "reported_owner_text" in sql


@pytest.mark.asyncio
async def test_public_parcel_route_requests_redacted_owners(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookup = AsyncMock(side_effect=NotFoundError("not found"))
    monkeypatch.setattr(repository, "parcel_at", lookup)
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v2/parcels/at?lat=29.6&lng=-95.8")
    assert response.status_code == 404
    assert lookup.await_args.kwargs["include_owners"] is False


@pytest.mark.asyncio
async def test_authenticated_parcel_route_requests_owner_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        auth,
        "get_settings",
        lambda: Settings(trusted_identity_header="x-trusted-subject"),
    )
    monkeypatch.setattr(repository, "may_access_owner_data", AsyncMock(return_value=True))
    lookup = AsyncMock(side_effect=NotFoundError("not found"))
    monkeypatch.setattr(repository, "parcel_at", lookup)
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(
            "/api/v2/parcels/at?lat=29.6&lng=-95.8",
            headers={"x-trusted-subject": "auth0|user-123"},
        )
    assert response.status_code == 404
    assert lookup.await_args.kwargs["include_owners"] is True


@pytest.mark.asyncio
async def test_owner_data_requires_contributor_membership() -> None:
    session = AsyncMock()
    session.scalar.return_value = None
    assert await repository.may_access_owner_data(session, "auth0|viewer") is False
    sql = str(session.scalar.await_args.args[0])
    assert "workspace_member" in sql
    assert "role" in sql
