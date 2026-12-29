from __future__ import annotations

import asyncio
import os
import sqlite3
from datetime import datetime

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core.auth import UserContext
from app.core.membership import (
    MembershipContext,
    get_current_membership,
    get_optional_membership,
    require_role,
)
from app.main import app
from app.models import Organization, OrgRole


def _db_file() -> str:
    return os.environ["DATABASE_URL"].split("///", 1)[1]


def test_org_me_requires_auth() -> None:
    with TestClient(app) as client:
        assert client.get("/org/me").status_code == 401


def test_org_me_returns_404_without_membership() -> None:
    with TestClient(app) as client:
        response = client.get("/org/me", headers={"x-dev-user-id": "org-me-no-membership"})
    assert response.status_code == 404


def test_org_me_returns_organization_and_role() -> None:
    with TestClient(app) as client:  # startup creates the schema
        with sqlite3.connect(_db_file()) as conn:
            conn.execute(
                "INSERT INTO organizations (id, name, created_at) VALUES (?, ?, ?)",
                ("org-me-org", "Rutkowski Development", "2026-01-02 03:04:05.000000"),
            )
            conn.execute(
                "INSERT INTO organization_members (id, organization_id, user_id, role, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                ("org-me-member", "org-me-org", "org-me-user", "viewer", "2026-01-02 03:04:05.000000"),
            )
        response = client.get("/org/me", headers={"x-dev-user-id": "org-me-user"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["user_id"] == "org-me-user"
    assert body["role"] == "viewer"
    assert body["organization"]["id"] == "org-me-org"
    assert body["organization"]["name"] == "Rutkowski Development"
    assert body["organization"]["created_at"].startswith("2026-01-02T03:04:05")


def _membership(role: OrgRole) -> MembershipContext:
    return MembershipContext(
        user=UserContext(user_id="u-1", email="u@example.com"),
        organization=Organization(id="org-1", name="Org", created_at=datetime(2026, 1, 1)),
        role=role,
    )


def _guarded_app(membership: MembershipContext | None) -> TestClient:
    guarded = FastAPI()

    @guarded.get("/admin-only")
    async def admin_only(m: MembershipContext = Depends(require_role(OrgRole.admin))) -> dict[str, str]:
        return {"org": m.organization_id}

    @guarded.get("/writers")
    async def writers(m: MembershipContext = Depends(require_role("admin", "member"))) -> dict[str, str]:
        return {"role": m.role.value}

    @guarded.get("/any-member")
    async def any_member(m: MembershipContext = Depends(get_current_membership)) -> dict[str, str]:
        return {"role": m.role.value}

    async def fake_membership() -> MembershipContext | None:
        return membership

    guarded.dependency_overrides[get_optional_membership] = fake_membership
    return TestClient(guarded)


@pytest.mark.parametrize(
    ("role", "admin_only", "writers", "any_member"),
    [
        (OrgRole.admin, 200, 200, 200),
        (OrgRole.member, 403, 200, 200),
        (OrgRole.viewer, 403, 403, 200),
        (None, 403, 403, 403),
    ],
)
def test_require_role(role, admin_only, writers, any_member) -> None:
    client = _guarded_app(_membership(role) if role else None)
    assert client.get("/admin-only").status_code == admin_only
    assert client.get("/writers").status_code == writers
    assert client.get("/any-member").status_code == any_member


def test_require_role_rejects_unknown_or_missing_roles() -> None:
    with pytest.raises(ValueError):
        require_role("owner")
    with pytest.raises(ValueError):
        require_role()


def test_require_role_returns_membership() -> None:
    membership = _membership(OrgRole.member)
    dependency = require_role(OrgRole.member)
    assert asyncio.run(dependency(membership=membership)) is membership


def test_import_mapping_never_offers_tenant_columns_to_the_llm() -> None:
    from app.api.routes.imports import _contract_model_fields

    fields = _contract_model_fields()
    assert "organization_id" not in fields
    assert "owner_user_id" not in fields
    assert "advertiser_name" in fields
