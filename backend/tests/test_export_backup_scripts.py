from __future__ import annotations

import asyncio
import io
import json
import os
import sqlite3
import stat
import sys
import types
import zipfile
from datetime import date, datetime, timedelta

import openpyxl
import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from app.models.models import Contract, ImportSession, ImportStatus, Organization, OrganizationMember
from scripts import backup_full_zip, export_client_xlsx, monthly_export
from tests.conftest import create_expand_schema

IMPORT_AT = datetime(2026, 1, 10, 12, 0)  # naive UTC, like SQLite returns it
ARCHIVE_ORG_ID = "00000000-0000-0000-0000-000000000000"
NO_IMPORT_ORG_ID = "00000000-0000-0000-0000-000000000001"


class _MonthlyBucket:
    def __init__(self, corrupt_download=False):
        self.objects = {
            f"{ARCHIVE_ORG_ID}/{month}.xlsx": b"old"
            for month in ["2025-11", "2025-12", *(f"2026-{m:02}" for m in range(1, 12))]
        }
        self.objects[f"{ARCHIVE_ORG_ID}/notes.txt"] = b"unrelated"
        self.corrupt_download = corrupt_download
        self.removed = []

    def upload(self, path, data, options):
        self.objects[path] = data

    def download(self, path):
        return b"corrupt" if self.corrupt_download else self.objects[path]

    def list(self, prefix, options):
        names = sorted(path.removeprefix(prefix + "/") for path in self.objects if path.startswith(prefix + "/"))
        start = options["offset"]
        return [{"name": name} for name in names[start : start + options["limit"]]]

    def remove(self, paths):
        self.removed.extend(paths)
        for path in paths:
            del self.objects[path]


def _setup_monthly(monkeypatch, bucket, *, public=False, export_result=0):
    class FrozenDateTime:
        @staticmethod
        def now(tz):
            return datetime(2026, 12, 1, tzinfo=tz)

    def fake_export(args):
        assert "--require-base" in args
        out = args[args.index("--out-dir") + 1]
        with zipfile.ZipFile(f"{out}/export.xlsx", "w") as workbook:
            workbook.writestr("content", "test")
        return export_result

    storage = types.SimpleNamespace(
        get_bucket=lambda _: types.SimpleNamespace(public=public),
        from_=lambda _: bucket,
    )
    monkeypatch.setattr(monthly_export, "datetime", FrozenDateTime)
    monkeypatch.setattr(monthly_export, "get_settings", lambda: types.SimpleNamespace(
        supabase_url="https://example.supabase.co", supabase_service_role_key="key"
    ))
    monkeypatch.setattr(monthly_export, "create_client", lambda *_: types.SimpleNamespace(storage=storage))
    monkeypatch.setattr(export_client_xlsx, "main", fake_export)


def test_monthly_export_verifies_upload_and_keeps_latest_12(monkeypatch):
    bucket = _MonthlyBucket()
    _setup_monthly(monkeypatch, bucket)

    monthly_export.run(ARCHIVE_ORG_ID)

    assert bucket.removed == [f"{ARCHIVE_ORG_ID}/2025-11.xlsx", f"{ARCHIVE_ORG_ID}/2025-12.xlsx"]
    assert f"{ARCHIVE_ORG_ID}/2026-12.xlsx" in bucket.objects
    assert bucket.objects[f"{ARCHIVE_ORG_ID}/notes.txt"] == b"unrelated"


def test_monthly_export_rejects_future_files_without_deleting(monkeypatch):
    bucket = _MonthlyBucket()
    bucket.objects[f"{ARCHIVE_ORG_ID}/2027-01.xlsx"] = b"future"
    _setup_monthly(monkeypatch, bucket)

    with pytest.raises(RuntimeError, match="Future-dated"):
        monthly_export.run(ARCHIVE_ORG_ID)
    assert bucket.removed == []


@pytest.mark.parametrize("public,export_result,corrupt", [(True, 0, False), (False, 2, False), (False, 0, True)])
def test_monthly_export_never_prunes_after_failure(monkeypatch, public, export_result, corrupt):
    bucket = _MonthlyBucket(corrupt_download=corrupt)
    _setup_monthly(monkeypatch, bucket, public=public, export_result=export_result)

    with pytest.raises(RuntimeError):
        monthly_export.run(ARCHIVE_ORG_ID)
    assert bucket.removed == []
    if export_result:
        assert f"{ARCHIVE_ORG_ID}/2026-12.xlsx" not in bucket.objects


def _make_db(path) -> str:
    url = f"sqlite+aiosqlite:///{path}"
    create_expand_schema(url)

    async def setup() -> None:
        engine = create_async_engine(url)
        async with engine.begin() as conn:
            for i, owner in enumerate(["owner-a", "owner-a", "owner-b"]):
                await conn.execute(
                    Contract.__table__.insert().values(
                        id=f"c{i}",
                        owner_user_id=owner,
                        advertiser_name="X",
                        city=f"City{i}",
                        start_date=date(2026, 1, 1),
                        expiry_date=date(2026, 12, 31),
                        monthly_rent_net=100,
                        photo_path=f"{owner}/c{i}/photo.jpg" if i != 1 else None,
                    )
                )
        await engine.dispose()

    asyncio.run(setup())
    return url


def test_export_only_includes_selected_owners(tmp_path, monkeypatch):
    url = _make_db(tmp_path / "db.sqlite")
    monkeypatch.setattr(export_client_xlsx, "get_settings", lambda: types.SimpleNamespace(database_url=url))
    monkeypatch.setenv("BILLBOARDHUB_CLIENTS", json.dumps({"Firma A": ["owner-a"]}))

    assert export_client_xlsx.main(["--client", "Firma A", "--out-dir", str(tmp_path), "--month", "2026-12"]) == 0

    ws = openpyxl.load_workbook(tmp_path / "Firma_A_2026-12.xlsx").active
    rows = list(ws.iter_rows(values_only=True))
    header = rows[0]
    assert header[:3] == ("l.p.", "miasto", "lokalizacja")
    data = [dict(zip(header, r)) for r in rows[1:]]
    assert sorted(r["contract_id"] for r in data) == ["c0", "c1"]
    assert {r["owner_user_id"] for r in data} == {"owner-a"}
    assert data[0]["czas trwania umowy"] == "01.01.2026-31.12.2026"


def test_backup_zip_contains_tables_and_photos(tmp_path, monkeypatch):
    url = _make_db(tmp_path / "db.sqlite")
    settings = types.SimpleNamespace(
        database_url=url,
        supabase_url="https://example.supabase.co",
        supabase_service_role_key="key",
        contract_photo_bucket="contract-photos",
    )
    monkeypatch.setattr(backup_full_zip, "get_settings", lambda: settings)

    class FakeBucket:
        def download(self, path: str) -> bytes:
            if path.startswith("owner-b"):
                raise RuntimeError("not found")
            return b"jpeg:" + path.encode()

    fake_client = types.SimpleNamespace(storage=types.SimpleNamespace(from_=lambda _b: FakeBucket()))
    monkeypatch.setitem(sys.modules, "supabase", types.SimpleNamespace(create_client=lambda *_: fake_client))

    assert backup_full_zip.main(["--out-dir", str(tmp_path / "out")]) == 2

    [zip_path] = (tmp_path / "out").glob("billboardhub_backup_*.zip")
    if os.name == "posix":
        assert stat.S_IMODE(zip_path.stat().st_mode) == 0o600
    with zipfile.ZipFile(zip_path) as zf:
        contracts = json.loads(zf.read("db/contracts.json"))
        assert sorted(c["id"] for c in contracts) == ["c0", "c1", "c2"]
        assert zf.read("storage/contract-photos/owner-a/c0/photo.jpg") == b"jpeg:owner-a/c0/photo.jpg"
        manifest = json.loads(zf.read("manifest.json"))
    assert manifest["tables"]["contracts"] == 3
    assert manifest["storage"]["ok"] == 1
    assert [f["path"] for f in manifest["storage"]["failed"]] == ["owner-b/c2/photo.jpg"]


def test_backup_requested_pg_dump_unavailable_is_failure(tmp_path, monkeypatch, capsys):
    url = _make_db(tmp_path / "db.sqlite")
    monkeypatch.setattr(backup_full_zip, "get_settings", lambda: types.SimpleNamespace(
        database_url=url, contract_photo_bucket="contract-photos"
    ))

    assert backup_full_zip.main(["--out-dir", str(tmp_path / "out"), "--skip-storage", "--pg-dump"]) == 2
    assert "pg_dump was requested but unavailable" in capsys.readouterr().err
    [zip_path] = (tmp_path / "out").glob("*.zip")
    with zipfile.ZipFile(zip_path) as zf:
        assert json.loads(zf.read("manifest.json"))["pg_dump"] is False


def test_pg_dump_does_not_expose_password_in_command_line(monkeypatch):
    calls = []
    monkeypatch.setattr(backup_full_zip.shutil, "which", lambda _: "/usr/bin/pg_dump")

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return types.SimpleNamespace(stdout=b"dump")

    monkeypatch.setattr(backup_full_zip.subprocess, "run", run)
    assert backup_full_zip.run_pg_dump("postgresql+asyncpg://user:secret@example.com/db") == b"dump"
    args, kwargs = calls[0]
    assert "secret" not in str(args)
    assert kwargs["env"]["PGPASSWORD"] == "secret"


@pytest.mark.parametrize("argv", [[], ["--client", "Unknown"]])
def test_export_requires_known_client(argv, monkeypatch):
    monkeypatch.setenv("BILLBOARDHUB_CLIENTS", "{}")
    with pytest.raises(SystemExit):
        export_client_xlsx.main(argv)


def _base_workbook_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Suwałki"
    ws.append(["l.p.", "miasto", "koszt"])
    ws.append([1, "Suwałki", 100])
    ws["D2"] = "=C2*12"
    wb.create_sheet("Przeklejki ")
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _make_import_scenario_db(path) -> str:
    """owner-a: one imported file (completed), one edited after it, one created in the app."""
    url = f"sqlite+aiosqlite:///{path}"
    create_expand_schema(url)
    contracts = [
        ("c-import", "owner-a", "base.xlsx", IMPORT_AT - timedelta(days=1), None),
        ("c-edited", "owner-a", "base.xlsx", IMPORT_AT + timedelta(days=1), None),
        ("c-seconds-after", "owner-a", "base.xlsx", IMPORT_AT + timedelta(seconds=30), None),
        ("c-app", "owner-a", None, IMPORT_AT + timedelta(days=2), "a\x0bb"),
        ("c-other-owner", "owner-b", None, IMPORT_AT + timedelta(days=2), None),
    ]
    sessions = [
        ("s-old", "old.xlsx", ImportStatus.completed, IMPORT_AT - timedelta(days=30), "owner-a/old.xlsx"),
        ("s-latest", "base.xlsx", ImportStatus.completed, IMPORT_AT, "owner-a/base.xlsx"),
        ("s-pending", "new.xlsx", ImportStatus.mapped, None, "owner-a/pending.xlsx"),
    ]

    async def setup() -> None:
        engine = create_async_engine(url)
        async with engine.begin() as conn:
            for contract_id, owner, source, updated_at, notes in contracts:
                await conn.execute(
                    Contract.__table__.insert().values(
                        id=contract_id,
                        owner_user_id=owner,
                        source_file_name=source,
                        advertiser_name="X",
                        city="Suwałki",
                        notes=notes,
                        expiry_date=date(2026, 12, 31),
                        created_at=IMPORT_AT - timedelta(days=60),
                        updated_at=updated_at,
                    )
                )
            for session_id, file_name, status, completed_at, archived_path in sessions:
                pointer = {"bucket": "client-imports", "path": archived_path, "file_name": file_name}
                await conn.execute(
                    ImportSession.__table__.insert().values(
                        id=session_id,
                        owner_user_id="owner-a",
                        original_file_name=file_name,
                        file_type="xlsx",
                        status=status,
                        completed_at=completed_at,
                        storage_path=json.dumps({"all_rows": [], "archived_file": pointer}),
                    )
                )
        await engine.dispose()

    asyncio.run(setup())
    return url


def _column(ws, header: str) -> list:
    rows = list(ws.iter_rows(values_only=True))
    return [row[rows[0].index(header)] for row in rows[1:]]


@pytest.fixture
def org_export_args(tmp_path, monkeypatch):
    url = f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"
    create_expand_schema(url)
    with sqlite3.connect(tmp_path / "db.sqlite") as db:
        db.execute("ALTER TABLE contracts ADD COLUMN service_provider TEXT")
        db.execute("ALTER TABLE contracts ADD COLUMN service_date_text TEXT")

    async def setup() -> None:
        engine = create_async_engine(url)
        async with engine.begin() as conn:
            await conn.execute(
                Organization.__table__.insert(),
                [
                    {"id": "a", "name": "Team A"},
                    {"id": "b", "name": "Team B"},
                    {"id": "c", "name": "   "},
                    {"id": "empty", "name": "Empty"},
                    {"id": ARCHIVE_ORG_ID, "name": "Archive"},
                    {"id": NO_IMPORT_ORG_ID, "name": "No Import"},
                ],
            )
            await conn.execute(
                OrganizationMember.__table__.insert(),
                [
                    {"organization_id": "a", "user_id": "owner-a"},
                    {"organization_id": "a", "user_id": "owner-b"},
                    {"organization_id": "b", "user_id": "owner-c"},
                    {"organization_id": "c", "user_id": "owner-d"},
                    {"organization_id": NO_IMPORT_ORG_ID, "user_id": "owner-e"},
                ],
            )
            # The same original owner can have rows in several scopes, including unassigned rows.
            for contract_id, owner, org_id in [
                ("shared-a", "owner-a", "a"),
                ("shared-b", "owner-b", "a"),
                ("other", "owner-a", "b"),
                ("no-import", "owner-b", "c"),
                ("unassigned", "owner-a", None),
                ("sealed", "owner-a", ARCHIVE_ORG_ID),
            ]:
                await conn.execute(
                    Contract.__table__.insert().values(
                        id=contract_id,
                        owner_user_id=owner,
                        organization_id=org_id,
                        advertiser_name="X",
                        expiry_date=date(2026, 12, 31),
                        service_provider="Service A" if contract_id == "shared-a" else None,
                        service_date_text="2027-01" if contract_id == "shared-a" else None,
                    )
                )
            for label, owner, org_id, status, days in [
                ("old", "owner-a", "a", ImportStatus.completed, -1),
                ("shared", "owner-b", "a", ImportStatus.completed, 0),
                ("failed", "owner-a", "a", ImportStatus.failed, 1),
                ("other", "owner-b", "b", ImportStatus.completed, 2),
                ("unassigned", "owner-b", None, ImportStatus.completed, 3),
                ("sealed", "owner-a", ARCHIVE_ORG_ID, ImportStatus.completed, 4),
            ]:
                pointer = {"bucket": "client-imports", "path": f"{owner}/{label}.xlsx"}
                await conn.execute(
                    ImportSession.__table__.insert().values(
                        owner_user_id=owner,
                        organization_id=org_id,
                        original_file_name=f"{label}.xlsx",
                        file_type="xlsx",
                        status=status,
                        completed_at=IMPORT_AT + timedelta(days=days),
                        storage_path=json.dumps({"archived_file": pointer}),
                    )
                )
        await engine.dispose()

    asyncio.run(setup())
    monkeypatch.setattr(export_client_xlsx, "get_settings", lambda: types.SimpleNamespace(database_url=url))
    monkeypatch.setattr(export_client_xlsx, "load_clients", lambda: pytest.fail("unexpected client lookup"))
    monkeypatch.setattr(export_client_xlsx, "download_archived_file", lambda *_: pytest.fail("unexpected download"))
    return ["--out-dir", str(tmp_path), "--month", "2026-12"]


def test_org_export_shares_contracts_and_latest_completed_import_only_in_org(org_export_args, tmp_path, monkeypatch):
    downloaded = []

    def fake_download(bucket, path):
        downloaded.append((bucket, path))
        return _base_workbook_bytes()

    monkeypatch.setattr(export_client_xlsx, "download_archived_file", fake_download)
    assert export_client_xlsx.main([*org_export_args, "--org-id", " a "]) == 0
    assert downloaded == [("client-imports", "owner-b/shared.xlsx")]
    wb = openpyxl.load_workbook(tmp_path / "Team_A_2026-12.xlsx")
    assert wb["BH info"]["B1"].value == "Team A"
    assert "shared.xlsx" in wb["BH info"]["B4"].value
    assert _column(wb["BH ID i zdjęcia"], "contract_id") == ["shared-a", "shared-b"]
    assert _column(wb["BH ID i zdjęcia"], "owner_user_id") == ["owner-a", "owner-b"]
    assert _column(wb["BH ID i zdjęcia"], "firma serwisująca") == ["Service A", None]
    assert _column(wb["BH ID i zdjęcia"], "termin serwisu") == ["2027-01", None]
    assert _column(wb["BH dodane w aplikacji"], "firma serwisująca") == ["Service A", None]


def test_org_export_local_base_and_label_do_not_change_scope(org_export_args, tmp_path):
    base = tmp_path / "base.xlsx"
    base.write_bytes(_base_workbook_bytes())
    assert export_client_xlsx.main(
        [*org_export_args, "--org-id", "b", "--name", "Custom Label", "--base-file", str(base)]
    ) == 0
    wb = openpyxl.load_workbook(tmp_path / "Custom_Label_2026-12.xlsx")
    assert wb["BH info"]["B1"].value == "Custom Label"
    assert "other.xlsx" in wb["BH info"]["B4"].value
    assert _column(wb["BH ID i zdjęcia"], "contract_id") == ["other"]


def test_org_export_without_import_never_uses_owner_archive(org_export_args, tmp_path, capsys):
    assert export_client_xlsx.main([*org_export_args, "--org-id", "c"]) == 0
    assert "organization c" in capsys.readouterr().out
    wb = openpyxl.load_workbook(tmp_path / "org_c_2026-12.xlsx")
    assert wb.sheetnames == ["Umowy"]
    assert _column(wb["Umowy"], "contract_id") == ["no-import"]


def test_org_export_require_base_refuses_database_only_snapshot(org_export_args, tmp_path, capsys):
    assert export_client_xlsx.main([*org_export_args, "--org-id", "c", "--require-base"]) == 2
    assert "no archived original workbook" in capsys.readouterr().err
    assert not list(tmp_path.glob("*.xlsx"))


def test_monthly_export_does_not_upload_without_original(org_export_args, monkeypatch):
    bucket = _MonthlyBucket()
    real_export = export_client_xlsx.main
    _setup_monthly(monkeypatch, bucket)
    monkeypatch.setattr(export_client_xlsx, "main", real_export)

    with pytest.raises(RuntimeError, match="nothing uploaded"):
        monthly_export.run(NO_IMPORT_ORG_ID)
    assert not any(path.startswith(f"{NO_IMPORT_ORG_ID}/") for path in bucket.objects)
    assert bucket.removed == []


@pytest.mark.parametrize(
    "argv, reason",
    [
        (["--org-id", ""], "non-blank --org-id"),
        (["--org-id", "  "], "non-blank --org-id"),
        (["--org-id", "a", "--org-id", "b"], "exactly one"),
        (["--org-id", "a", "--client", "Team A"], "--org-id cannot be combined"),
        (["--org-id", "a", "--owner-id", "owner-a"], "--org-id cannot be combined"),
    ],
)
def test_org_export_rejects_blank_or_mixed_scope(argv, reason, monkeypatch, capsys):
    monkeypatch.setenv("BILLBOARDHUB_CLIENTS", "{}")
    monkeypatch.setattr(export_client_xlsx, "get_settings", lambda: pytest.fail("unexpected database access"))
    with pytest.raises(SystemExit) as exc:
        export_client_xlsx.main(argv)
    assert exc.value.code == 2
    assert reason in capsys.readouterr().err


@pytest.mark.parametrize(
    "org_id, reason",
    [
        ("missing", "Unknown organization"),
        ("empty", "has no members"),
        (ARCHIVE_ORG_ID, "has no members"),
    ],
)
def test_org_export_refuses_unknown_or_memberless_org(org_export_args, tmp_path, capsys, org_id, reason):
    with pytest.raises(SystemExit) as exc:
        export_client_xlsx.main([*org_export_args, "--org-id", org_id, "--name", "Override"])
    assert exc.value.code == 2
    assert reason in capsys.readouterr().err
    assert not list(tmp_path.glob("*.xlsx"))


@pytest.mark.parametrize("table", ["contracts", "import_sessions", "organizations", "organization_members"])
def test_org_export_requires_complete_org_schema(org_export_args, tmp_path, capsys, table):
    raw = sqlite3.connect(tmp_path / "db.sqlite")
    if table in {"contracts", "import_sessions"}:
        raw.execute(f"ALTER TABLE {table} RENAME COLUMN organization_id TO legacy_id")
    else:
        raw.execute(f"DROP TABLE {table}")
    raw.close()
    with pytest.raises(SystemExit) as exc:
        export_client_xlsx.main([*org_export_args, "--org-id", "a"])
    assert exc.value.code == 2
    assert f"organizations schema (missing {table}." in capsys.readouterr().err
    assert not list(tmp_path.glob("*.xlsx"))


def test_export_appends_bh_sheets_to_archived_original(tmp_path, monkeypatch):
    url = _make_import_scenario_db(tmp_path / "db.sqlite")
    monkeypatch.setattr(export_client_xlsx, "get_settings", lambda: types.SimpleNamespace(database_url=url))
    monkeypatch.setenv("BILLBOARDHUB_CLIENTS", json.dumps({"Firma A": ["owner-a"]}))
    downloaded = []

    def fake_download(bucket, path):
        downloaded.append((bucket, path))
        return _base_workbook_bytes()

    monkeypatch.setattr(export_client_xlsx, "download_archived_file", fake_download)

    assert export_client_xlsx.main(["--client", "Firma A", "--out-dir", str(tmp_path), "--month", "2026-12"]) == 0

    # The original of the latest *completed* import is used, not older or unfinished ones.
    assert downloaded == [("client-imports", "owner-a/base.xlsx")]
    wb = openpyxl.load_workbook(tmp_path / "Firma_A_2026-12.xlsx")
    assert wb.sheetnames == [
        "Suwałki",
        "Przeklejki ",
        "BH info",
        "BH dodane w aplikacji",
        "BH zmienione po imporcie",
        "BH ID i zdjęcia",
    ]
    assert wb["Suwałki"]["D2"].value == "=C2*12"
    assert wb["Suwałki"]["B2"].value == "Suwałki"
    assert wb.calculation.fullCalcOnLoad is True

    assert _column(wb["BH dodane w aplikacji"], "contract_id") == ["c-app"]
    assert _column(wb["BH dodane w aplikacji"], "uwagi") == ["ab"]
    assert _column(wb["BH zmienione po imporcie"], "contract_id") == ["c-edited"]
    ids = dict(zip(_column(wb["BH ID i zdjęcia"], "contract_id"), _column(wb["BH ID i zdjęcia"], "zmiana")))
    assert ids == {
        "c-app": "dodana w aplikacji",
        "c-edited": "zmieniona po imporcie",
        "c-import": None,  # an empty cell reads back as None
        "c-seconds-after": None,
    }
    info = {row[0]: row[1] for row in wb["BH info"].iter_rows(values_only=True) if row[0]}
    assert (info["Umowy w bazie"], info["Dodane w aplikacji"], info["Zmienione po imporcie"]) == (4, 1, 1)


def test_export_base_file_option_works_without_archive(tmp_path, monkeypatch):
    url = _make_db(tmp_path / "db.sqlite")
    monkeypatch.setattr(export_client_xlsx, "get_settings", lambda: types.SimpleNamespace(database_url=url))
    monkeypatch.setenv("BILLBOARDHUB_CLIENTS", json.dumps({"Firma A": ["owner-a"]}))

    def no_download(*_):
        raise AssertionError("--base-file must not touch Storage")

    monkeypatch.setattr(export_client_xlsx, "download_archived_file", no_download)
    base = tmp_path / "client.xlsx"
    base.write_bytes(_base_workbook_bytes())

    assert export_client_xlsx.main(
        ["--client", "Firma A", "--out-dir", str(tmp_path), "--month", "2026-12", "--base-file", str(base)]
    ) == 0

    wb = openpyxl.load_workbook(tmp_path / "Firma_A_2026-12.xlsx")
    assert wb.sheetnames[:2] == ["Suwałki", "Przeklejki "]
    # No import recorded, so nothing can be called "changed"; app-created contracts are still listed.
    assert sorted(_column(wb["BH dodane w aplikacji"], "contract_id")) == ["c0", "c1"]
    assert _column(wb["BH zmienione po imporcie"], "contract_id") == []


def test_export_falls_back_and_fails_loudly_when_archived_original_is_missing(tmp_path, monkeypatch):
    url = _make_import_scenario_db(tmp_path / "db.sqlite")
    monkeypatch.setattr(export_client_xlsx, "get_settings", lambda: types.SimpleNamespace(database_url=url))
    monkeypatch.setenv("BILLBOARDHUB_CLIENTS", json.dumps({"Firma A": ["owner-a"]}))

    def missing(*_):
        raise RuntimeError("Object not found")

    monkeypatch.setattr(export_client_xlsx, "download_archived_file", missing)

    assert export_client_xlsx.main(["--client", "Firma A", "--out-dir", str(tmp_path), "--month", "2026-12"]) == 2

    wb = openpyxl.load_workbook(tmp_path / "Firma_A_2026-12.xlsx")
    assert wb.sheetnames == ["Umowy"]
    assert len(_column(wb["Umowy"], "contract_id")) == 4


def test_scripts_work_on_db_older_than_models(tmp_path, monkeypatch):
    """Production may lag behind app.models (e.g. before the organizations migration)."""
    db_path = tmp_path / "old.sqlite"
    raw = sqlite3.connect(db_path)
    raw.executescript(
        """
        CREATE TABLE contracts (
            id VARCHAR(36) PRIMARY KEY, owner_user_id VARCHAR(64), city VARCHAR(120),
            location_address VARCHAR(255), source_file_name VARCHAR(255), photo_path VARCHAR(512),
            created_at DATETIME, updated_at DATETIME, legacy_note TEXT
        );
        CREATE TABLE import_sessions (
            id VARCHAR(36) PRIMARY KEY, owner_user_id VARCHAR(64), original_file_name VARCHAR(255),
            status VARCHAR(20), completed_at DATETIME, storage_path TEXT
        );
        INSERT INTO contracts VALUES
            ('c1', 'owner-a', 'Suwałki', 'Ul. 1', NULL, NULL,
             '2026-01-01 00:00:00', '2026-01-02 00:00:00', 'kept');
        """
    )
    raw.close()
    url = f"sqlite+aiosqlite:///{db_path}"
    monkeypatch.setenv("BILLBOARDHUB_CLIENTS", json.dumps({"Firma A": ["owner-a"]}))
    monkeypatch.setattr(export_client_xlsx, "get_settings", lambda: types.SimpleNamespace(database_url=url))
    settings = types.SimpleNamespace(database_url=url, contract_photo_bucket="contract-photos")
    monkeypatch.setattr(backup_full_zip, "get_settings", lambda: settings)

    assert export_client_xlsx.main(["--client", "Firma A", "--out-dir", str(tmp_path), "--month", "2026-12"]) == 0
    wb = openpyxl.load_workbook(tmp_path / "Firma_A_2026-12.xlsx")
    assert _column(wb["Umowy"], "contract_id") == ["c1"]

    owners = ["--owner-id", "owner-a", "--owner-id", "owner-b", "--name", "Owners"]
    assert export_client_xlsx.main([*owners, "--out-dir", str(tmp_path), "--month", "2026-12"]) == 0
    wb = openpyxl.load_workbook(tmp_path / "Owners_2026-12.xlsx")
    assert _column(wb["Umowy"], "contract_id") == ["c1"]

    assert backup_full_zip.main(["--out-dir", str(tmp_path / "out")]) == 0
    [zip_path] = (tmp_path / "out").glob("billboardhub_backup_*.zip")
    with zipfile.ZipFile(zip_path) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        contracts = json.loads(zf.read("db/contracts.json"))
    assert manifest["tables"] == {"contracts": 1, "import_sessions": 0}
    assert contracts[0]["legacy_note"] == "kept"


def test_backup_zip_includes_archived_import_files(tmp_path, monkeypatch):
    url = _make_import_scenario_db(tmp_path / "db.sqlite")
    settings = types.SimpleNamespace(
        database_url=url,
        supabase_url="https://example.supabase.co",
        supabase_service_role_key="key",
        contract_photo_bucket="contract-photos",
    )
    monkeypatch.setattr(backup_full_zip, "get_settings", lambda: settings)

    class FakeStorage:
        def from_(self, bucket: str):
            return types.SimpleNamespace(download=lambda path: f"{bucket}:{path}".encode())

    fake_client = types.SimpleNamespace(storage=FakeStorage())
    monkeypatch.setitem(sys.modules, "supabase", types.SimpleNamespace(create_client=lambda *_: fake_client))

    assert backup_full_zip.main(["--out-dir", str(tmp_path / "out")]) == 0

    [zip_path] = (tmp_path / "out").glob("billboardhub_backup_*.zip")
    with zipfile.ZipFile(zip_path) as zf:
        for name in ("old", "base", "pending"):
            assert zf.read(f"storage/client-imports/owner-a/{name}.xlsx") == f"client-imports:owner-a/{name}.xlsx".encode()
        manifest = json.loads(zf.read("manifest.json"))
    assert manifest["import_files"] == {"ok": 3, "failed": []}
