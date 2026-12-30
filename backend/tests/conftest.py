"""Test isolation: SQLite file DB + disable external LLM for deterministic imports."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from alembic import command
from alembic.config import Config

_root = Path(__file__).resolve().parent
_db_path = _root / "_pytest_billboardhub.sqlite"

# Import archiving uploads to Supabase Storage when configured; tests must never reach a real project.
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_SERVICE_ROLE_KEY"] = ""
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_db_path}"
os.environ["IMPORT_USE_LLM"] = "false"
# Route tests authenticate via x-dev-user-* headers; production default is disabled.
os.environ["ALLOW_DEV_AUTH_HEADERS"] = "true"


def pytest_sessionstart(session: object) -> None:
    _db_path.unlink(missing_ok=True)


def migration_config(url: str) -> Config:
    cfg = Config(str(_root.parent / "alembic.ini"))
    cfg.cmd_opts = argparse.Namespace(x=[f"dburl={url}"])
    return cfg


def create_expand_schema(url: str) -> None:
    """The pre-cutover schema still accepts rows without an organization."""
    command.upgrade(migration_config(url), "0002")


def set_membership(
    user_id: str,
    *,
    role: str = "member",
    organization_id: str | None = None,
    organization_name: str | None = None,
) -> str:
    """Put a dev-header test user into an organization (replacing any previous membership).

    Without `organization_id` the user gets a fresh organization of their own, so tests stay
    isolated by default. Returns the organization id; pass it to colleagues to share data.
    """
    import uuid

    from sqlalchemy import create_engine, delete
    from sqlalchemy.orm import Session

    from app.models import Base, Organization, OrganizationMember, OrgRole

    engine = create_engine(f"sqlite:///{_db_path}")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            org_id = organization_id or str(uuid.uuid4())
            if session.get(Organization, org_id) is None:
                session.add(Organization(id=org_id, name=organization_name or f"Test org {user_id}"))
            session.execute(delete(OrganizationMember).where(OrganizationMember.user_id == user_id))
            session.add(OrganizationMember(organization_id=org_id, user_id=user_id, role=OrgRole(role)))
            session.commit()
            return org_id
    finally:
        engine.dispose()
