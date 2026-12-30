from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import types
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.main import app
from app.services import import_archive
from tests.conftest import set_membership


def _configured(monkeypatch: pytest.MonkeyPatch, calls: list) -> None:
    settings = types.SimpleNamespace(
        supabase_url="https://example.supabase.co",
        supabase_service_role_key="service-role",
        import_archive_bucket="client-imports",
    )
    monkeypatch.setattr(import_archive, "get_settings", lambda: settings)

    class FakeBucket:
        def upload(self, path, data, options):
            calls.append(("upload", path, data, options))

    class FakeStorage:
        def from_(self, bucket):
            calls.append(("bucket", bucket))
            return FakeBucket()

    monkeypatch.setattr(import_archive, "create_client", lambda *_: types.SimpleNamespace(storage=FakeStorage()))


def test_archive_is_noop_without_supabase_config(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = types.SimpleNamespace(supabase_url="", supabase_service_role_key="", import_archive_bucket="b")
    monkeypatch.setattr(import_archive, "get_settings", lambda: settings)

    def fail(*_):
        raise AssertionError("Storage must not be touched when Supabase is not configured")

    monkeypatch.setattr(import_archive, "create_client", fail)

    assert asyncio.run(import_archive.archive_uploaded_file("owner", "a.xlsx", b"data")) is None


def test_archive_uploads_content_addressed_object(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list = []
    _configured(monkeypatch, calls)

    pointer = asyncio.run(import_archive.archive_uploaded_file("owner-1", "Umowy Łódź 2026.xlsx", b"bytes"))

    digest = hashlib.sha256(b"bytes").hexdigest()
    assert pointer == {
        "bucket": "client-imports",
        "path": f"owner-1/{digest[:16]}_Umowy_Lodz_2026.xlsx",
        "sha256": digest,
        "size": 5,
        "file_name": "Umowy Łódź 2026.xlsx",
    }
    assert ("bucket", "client-imports") in calls
    [(_, path, data, options)] = [c for c in calls if c[0] == "upload"]
    assert (path, data) == (pointer["path"], b"bytes")
    assert options["upsert"] == "true"
    assert options["content-type"].endswith("spreadsheetml.sheet")


def test_archive_failure_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _configured(monkeypatch, [])

    def boom(*_):
        raise RuntimeError("Bucket not found")

    monkeypatch.setattr(import_archive, "_upload", boom)

    assert asyncio.run(import_archive.archive_uploaded_file("owner", "a.xlsx", b"data")) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (json.dumps({"archived_file": {"bucket": "b", "path": "p"}}), {"bucket": "b", "path": "p"}),
        (json.dumps({"archived_file": {"bucket": "b"}}), None),
        (json.dumps({"all_rows": []}), None),
        ("not json", None),
        (None, None),
    ],
)
def test_archived_file_from_session(raw: str | None, expected: dict | None) -> None:
    assert import_archive.archived_file_from_session(raw) == expected


def test_guess_mapping_batch_archives_once_and_stores_pointer(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list = []

    async def fake_archive(owner_user_id: str, file_name: str, file_bytes: bytes) -> dict:
        calls.append((owner_user_id, file_name, len(file_bytes)))
        return {"bucket": "client-imports", "path": "u/abc_s.xlsx", "sha256": "abc", "size": 1, "file_name": file_name}

    monkeypatch.setattr("app.api.routes.imports.archive_uploaded_file", fake_archive)

    workbook = Workbook()
    workbook.active.title = "Arkusz A"
    workbook.active.append(["Miasto", "Adres"])
    workbook.active.append(["Suwałki", "Adres 1"])
    second = workbook.create_sheet("Arkusz B")
    second.append(["Miasto", "Adres"])
    second.append(["Białystok", "Adres 2"])
    buffer = BytesIO()
    workbook.save(buffer)

    with TestClient(app) as client:
        set_membership("archive-hook-user")
        response = client.post(
            "/imports/guess-mapping-batch",
            headers={"x-dev-user-id": "archive-hook-user"},
            files={"file": ("s.xlsx", buffer.getvalue(), "application/octet-stream")},
            data={"sheet_names": ["Arkusz A", "Arkusz B"], "header_row_1based": "1"},
        )

    assert response.status_code == 200, response.text
    session_ids = [sheet["proposal"]["session_id"] for sheet in response.json()["sheets"]]
    assert len(session_ids) == 2
    assert calls == [("archive-hook-user", "s.xlsx", len(buffer.getvalue()))]

    db_file = os.environ["DATABASE_URL"].split("///", 1)[1]
    with sqlite3.connect(db_file) as conn:
        stored = [
            json.loads(conn.execute("SELECT storage_path FROM import_sessions WHERE id = ?", (sid,)).fetchone()[0])
            for sid in session_ids
        ]
    assert [payload["archived_file"]["path"] for payload in stored] == ["u/abc_s.xlsx"] * 2
    assert all(payload["all_rows"] for payload in stored)


def test_guess_mapping_without_archive_pointer_keeps_session_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_archive(*_args) -> None:
        return None

    monkeypatch.setattr("app.api.routes.imports.archive_uploaded_file", no_archive)

    with TestClient(app) as client:
        set_membership("archive-hook-user-2")
        response = client.post(
            "/imports/guess-mapping",
            headers={"x-dev-user-id": "archive-hook-user-2"},
            files={"file": ("plain.csv", b"Miasto,Adres\nSuwalki,Adres 1\n", "text/csv")},
        )

    assert response.status_code == 200, response.text
    db_file = os.environ["DATABASE_URL"].split("///", 1)[1]
    with sqlite3.connect(db_file) as conn:
        raw = conn.execute(
            "SELECT storage_path FROM import_sessions WHERE id = ?", (response.json()["session_id"],)
        ).fetchone()[0]
    assert "archived_file" not in json.loads(raw)
