from __future__ import annotations

import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from landlens_v2.api import auth, repository
from landlens_v2.api.errors import ForbiddenError, NotFoundError
from landlens_v2.api.main import create_app
from landlens_v2.db.models import WorkspaceMember
from landlens_v2.db.session import Settings


def test_development_postgres_port_is_loopback_only() -> None:
    compose = (Path(__file__).parents[1] / "docker-compose.yml").read_text()
    assert '"127.0.0.1:5432:5432"' in compose
    assert '\n      - "5432:5432"' not in compose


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
async def test_site_delete_is_idempotent_after_workspace_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    authorize = AsyncMock()
    monkeypatch.setattr(repository, "require_workspace_access", authorize)
    session = AsyncMock()
    session.scalar.return_value = None
    workspace_id = uuid.uuid4()
    site_id = uuid.uuid4()
    client_site_id = uuid.uuid4()

    await repository.delete_site(session, workspace_id, site_id, client_site_id, "auth0|owner")

    authorize.assert_awaited_once_with(session, workspace_id, "auth0|owner", repository.ADMIN_ROLES)
    lookup = str(session.scalar.await_args.args[0])
    assert "site.workspace_id" in lookup
    assert "site.id" in lookup
    session.execute.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_site_delete_resolves_scoped_site_before_deleting_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(repository, "require_workspace_access", AsyncMock())
    session = AsyncMock()
    client_site_id = uuid.uuid4()
    session.scalar.return_value = MagicMock(client_site_id=client_site_id)

    await repository.delete_site(session, uuid.uuid4(), uuid.uuid4(), client_site_id, "auth0|owner")

    assert session.execute.await_count == 2
    first_mutation = str(session.execute.await_args_list[0].args[0])
    assert "DELETE FROM evidence" in first_mutation
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_site_delete_rejects_wrong_client_identity_before_evidence_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(repository, "require_workspace_access", AsyncMock())
    session = AsyncMock()
    session.scalar.return_value = MagicMock(client_site_id=uuid.uuid4())

    with pytest.raises(repository.ConflictError, match="client_site_id"):
        await repository.delete_site(
            session, uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), "auth0|owner"
        )

    session.execute.assert_not_awaited()
    session.commit.assert_not_awaited()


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
async def test_internal_owner_search_flag_cannot_bypass_privacy_boundary() -> None:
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
    assert "parcel_ownership" not in sql
    assert "reported_owner_text" not in sql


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
async def test_authenticated_parcel_route_still_redacts_owner_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        auth,
        "get_settings",
        lambda: Settings(trusted_identity_header="x-trusted-subject"),
    )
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
    assert lookup.await_args.kwargs["include_owners"] is False


@pytest.mark.asyncio
async def test_owner_data_requires_contributor_membership() -> None:
    session = AsyncMock()
    assert await repository.may_access_owner_data(session, "auth0|workspace-owner") is False
    session.assert_not_awaited()
