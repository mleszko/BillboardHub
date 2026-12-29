from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import sys
import types
import zipfile
from datetime import date, datetime, timedelta

import openpyxl
import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from app.models import Base
from app.models.models import Contract, ImportSession, ImportStatus
from scripts import backup_full_zip, export_client_xlsx

IMPORT_AT = datetime(2026, 1, 10, 12, 0)  # naive UTC, like SQLite returns it


def _make_db(path) -> str:
    url = f"sqlite+aiosqlite:///{path}"

    async def setup() -> None:
        engine = create_async_engine(url)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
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
    with zipfile.ZipFile(zip_path) as zf:
        contracts = json.loads(zf.read("db/contracts.json"))
        assert sorted(c["id"] for c in contracts) == ["c0", "c1", "c2"]
        assert zf.read("storage/contract-photos/owner-a/c0/photo.jpg") == b"jpeg:owner-a/c0/photo.jpg"
        manifest = json.loads(zf.read("manifest.json"))
    assert manifest["tables"]["contracts"] == 3
    assert manifest["storage"]["ok"] == 1
    assert [f["path"] for f in manifest["storage"]["failed"]] == ["owner-b/c2/photo.jpg"]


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
            await conn.run_sync(Base.metadata.create_all)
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
