from __future__ import annotations

import asyncio
import sqlite3
import types
from datetime import date, datetime

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from app.models import ARCHIVE_ORGANIZATION_ID
from app.models.models import Contract, HubertConversation, ImportSession, Profile
from scripts import add_org_member, backfill_organizations
from tests.conftest import create_expand_schema

PROFILES = [
    # user_id, email, company_name, created_at
    ("u-old", "old@acme.pl", "ACME sp. z o.o.", datetime(2026, 1, 1)),
    ("u-new", "New@Acme.pl", "  acme   SP. Z O.O. ", datetime(2026, 2, 1)),
    ("u-solo", "solo@other.pl", "Other", datetime(2026, 1, 15)),
    ("u-none", "none@x.pl", None, datetime(2026, 3, 1)),
]
CONTRACT_OWNERS = {"c-old": "u-old", "c-new": "u-new", "c-solo": "u-solo", "c-none": "u-none", "c-ghost": "ghost"}


def _make_db(path) -> str:
    url = f"sqlite+aiosqlite:///{path}"
    create_expand_schema(url)

    async def setup() -> None:
        engine = create_async_engine(url)
        async with engine.begin() as conn:
            for user_id, email, company, created_at in PROFILES:
                await conn.execute(
                    Profile.__table__.insert().values(
                        user_id=user_id, email=email, company_name=company, created_at=created_at, updated_at=created_at
                    )
                )
            for contract_id, owner in CONTRACT_OWNERS.items():
                await conn.execute(
                    Contract.__table__.insert().values(
                        id=contract_id, owner_user_id=owner, advertiser_name="X", expiry_date=date(2026, 12, 31)
                    )
                )
            await conn.execute(
                ImportSession.__table__.insert().values(
                    id="s-new", owner_user_id="u-new", original_file_name="a.xlsx", file_type="xlsx"
                )
            )
            await conn.execute(HubertConversation.__table__.insert().values(id="h-old", owner_user_id="u-old"))
        await engine.dispose()

    asyncio.run(setup())
    return url


def _use_db(monkeypatch, url: str) -> None:
    monkeypatch.setattr(backfill_organizations, "get_settings", lambda: types.SimpleNamespace(database_url=url))


def _query(path, sql: str) -> list[tuple]:
    with sqlite3.connect(path) as conn:
        return conn.execute(sql).fetchall()


def _members(path) -> dict[str, tuple[str, str]]:
    """user_id -> (organization name, role)"""
    rows = _query(
        path,
        "SELECT m.user_id, o.name, m.role FROM organization_members m "
        "JOIN organizations o ON o.id = m.organization_id",
    )
    return {user_id: (name, role) for user_id, name, role in rows}


def _contract_orgs(path) -> dict[str, str | None]:
    return dict(_query(path, "SELECT id, organization_id FROM contracts"))


def _snapshot(path) -> tuple:
    return (
        sorted(_query(path, "SELECT * FROM organizations")),
        sorted(_query(path, "SELECT * FROM organization_members")),
        sorted(_query(path, "SELECT id, organization_id FROM contracts")),
        sorted(_query(path, "SELECT id, organization_id FROM import_sessions")),
        sorted(_query(path, "SELECT id, organization_id FROM hubert_conversations")),
    )


def test_dry_run_is_default_and_writes_nothing(tmp_path, monkeypatch, capsys):
    db = tmp_path / "db.sqlite"
    _use_db(monkeypatch, _make_db(db))
    before = _snapshot(db)

    assert backfill_organizations.main([]) == 0

    assert _snapshot(db) == before
    out = capsys.readouterr().out
    assert "DRY RUN" in out
    assert "organizations created: 3, members added: 4" in out
    assert "contracts: 4 rows -> organization_id, 1 rows still without organization" in out


def test_apply_groups_by_company_and_is_idempotent(tmp_path, monkeypatch):
    db = tmp_path / "db.sqlite"
    url = _make_db(db)
    _use_db(monkeypatch, url)

    assert backfill_organizations.main(["--apply"]) == 0

    # Company names are matched case/whitespace-insensitively; oldest member becomes admin.
    assert _members(db) == {
        "u-old": ("ACME sp. z o.o.", "admin"),
        "u-new": ("ACME sp. z o.o.", "member"),
        "u-solo": ("Other", "admin"),
        "u-none": ("none@x.pl", "admin"),
    }
    orgs = _contract_orgs(db)
    assert orgs["c-old"] == orgs["c-new"] is not None
    assert len({orgs["c-old"], orgs["c-solo"], orgs["c-none"]}) == 3
    assert orgs["c-ghost"] is None  # owner without profile stays unassigned
    assert _query(db, "SELECT organization_id FROM import_sessions") == [(orgs["c-old"],)]
    assert _query(db, "SELECT organization_id FROM hubert_conversations") == [(orgs["c-old"],)]

    after_first = _snapshot(db)
    report = asyncio.run(backfill_organizations.run_backfill(url, apply=True))
    assert report.errors == []
    assert (report.organizations_created, report.members_added, report.members_promoted) == (0, 0, 0)
    assert set(report.rows_updated.values()) == {0}
    assert _snapshot(db) == after_first

    # Rows created later (before queries switch to organization_id) are picked up by a re-run.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO contracts (id, owner_user_id, advertiser_name, expiry_date, billboard_type, currency, "
            "contract_status, created_at, updated_at) VALUES ('c-later', 'u-new', 'X', '2026-12-31', 'other', "
            "'PLN', 'draft', '2026-04-01 00:00:00', '2026-04-01 00:00:00')"
        )
    report = asyncio.run(backfill_organizations.run_backfill(url, apply=True))
    assert report.rows_updated["contracts"] == 1
    assert _contract_orgs(db)["c-later"] == orgs["c-old"]


def test_single_org_with_admin_email(tmp_path, monkeypatch):
    db = tmp_path / "db.sqlite"
    _use_db(monkeypatch, _make_db(db))

    argv = ["--org-name", "Rutkowski Development", "--admin-email", "new@acme.pl", "--apply"]
    assert backfill_organizations.main(argv) == 0
    assert backfill_organizations.main(argv) == 0  # second run: no duplicates

    assert _members(db) == {
        "u-old": ("Rutkowski Development", "member"),
        "u-new": ("Rutkowski Development", "admin"),
        "u-solo": ("Rutkowski Development", "member"),
        "u-none": ("Rutkowski Development", "member"),
    }
    assert _query(db, "SELECT count(*) FROM organizations") == [(1,)]
    assert _query(db, "SELECT count(*) FROM contracts WHERE organization_id IS NULL") == [(1,)]


def test_admin_email_with_company_grouping_leaves_other_groups_an_admin(tmp_path, monkeypatch):
    db = tmp_path / "db.sqlite"
    _use_db(monkeypatch, _make_db(db))

    assert backfill_organizations.main(["--admin-email", "new@acme.pl", "--apply"]) == 0

    members = _members(db)
    assert members["u-new"] == ("ACME sp. z o.o.", "admin")
    assert members["u-old"] == ("ACME sp. z o.o.", "member")
    assert members["u-solo"] == ("Other", "admin")
    assert members["u-none"] == ("none@x.pl", "admin")


def test_admin_email_promotes_existing_member(tmp_path, monkeypatch):
    db = tmp_path / "db.sqlite"
    _use_db(monkeypatch, _make_db(db))

    assert backfill_organizations.main(["--apply"]) == 0
    assert backfill_organizations.main(["--admin-email", "new@acme.pl", "--apply"]) == 0

    members = _members(db)
    assert members["u-new"] == ("ACME sp. z o.o.", "admin")
    assert members["u-old"] == ("ACME sp. z o.o.", "admin")  # existing roles are never downgraded
    assert members["u-solo"] == ("Other", "admin")


def test_unknown_admin_email_fails_without_writing(tmp_path, monkeypatch, capsys):
    db = tmp_path / "db.sqlite"
    _use_db(monkeypatch, _make_db(db))
    before = _snapshot(db)

    assert backfill_organizations.main(["--admin-email", "nobody@x.pl", "--apply"]) == 1

    assert _snapshot(db) == before
    assert "nobody@x.pl" in capsys.readouterr().err


def test_missing_schema_is_reported(tmp_path, monkeypatch, capsys):
    db = tmp_path / "old.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE contracts (id TEXT PRIMARY KEY, owner_user_id TEXT)")
    _use_db(monkeypatch, f"sqlite+aiosqlite:///{db}")

    assert backfill_organizations.main(["--apply"]) == 1
    assert "alembic upgrade 0002" in capsys.readouterr().err


def test_selected_admin_only_and_sealed_archive(tmp_path, monkeypatch):
    db = tmp_path / "db.sqlite"
    url = _make_db(db)
    _use_db(monkeypatch, url)
    args = ["--org-name", "ACME", "--keep-user-id", "u-new"]
    before = _snapshot(db)
    timestamps = _query(db, "SELECT id, updated_at FROM contracts ORDER BY id")
    assert backfill_organizations.main(args) == 0
    assert _snapshot(db) == before

    assert backfill_organizations.main([*args, "--apply"]) == 0
    assert _members(db) == {"u-new": ("ACME", "admin")}
    org_id = _query(db, "SELECT organization_id FROM organization_members")[0][0]
    assert org_id != ARCHIVE_ORGANIZATION_ID
    assert _contract_orgs(db) == {
        cid: org_id if owner == "u-new" else ARCHIVE_ORGANIZATION_ID for cid, owner in CONTRACT_OWNERS.items()
    }
    assert _query(db, "SELECT organization_id FROM import_sessions") == [(org_id,)]
    assert _query(db, "SELECT organization_id FROM hubert_conversations") == [(ARCHIVE_ORGANIZATION_ID,)]
    assert _query(db, "SELECT id, updated_at FROM contracts ORDER BY id") == timestamps

    applied = _snapshot(db)
    assert backfill_organizations.main([*args, "--apply"]) == 0
    assert backfill_organizations.main(["--apply"]) == 1
    for email in ("old@acme.pl", "unknown@example.com"):
        report = asyncio.run(add_org_member.run_add_member(url, email=email, org_id=ARCHIVE_ORGANIZATION_ID, apply=True))
        assert report.errors and not report.applied
    with sqlite3.connect(db) as conn, pytest.raises(sqlite3.IntegrityError, match="no_archive"):
        conn.execute("UPDATE organization_members SET organization_id=?", (ARCHIVE_ORGANIZATION_ID,))
    assert _snapshot(db) == applied


def test_cutover_rejects_missing_user_and_conflicting_data(tmp_path):
    db = tmp_path / "db.sqlite"
    url = _make_db(db)
    for user_id in ("unknown", ""):
        report = asyncio.run(backfill_organizations.run_backfill(url, org_name="ACME", keep_user_id=user_id, apply=True))
        assert report.errors and not report.applied
    assert _members(db) == {}
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO organizations VALUES ('active', 'ACME', '2026-01-01')")
        conn.execute("UPDATE hubert_conversations SET organization_id='active'")
    before = _snapshot(db)
    report = asyncio.run(backfill_organizations.run_backfill(url, org_name="ACME", keep_user_id="u-new", apply=True))
    assert report.errors and not report.applied
    assert _snapshot(db) == before
