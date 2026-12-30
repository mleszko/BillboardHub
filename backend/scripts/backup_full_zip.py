"""Full quarterly backup: every DB table (JSON + CSV, original IDs) + Storage files -> one .zip.

Usage (from backend/):
    python -m scripts.backup_full_zip [--out-dir backups] [--skip-storage] [--pg-dump]

Zip layout:
    manifest.json             row counts, download results, created_at, source
    db/<table>.json|.csv      all rows of every table in the database's default schema, columns as
                              they exist in the DB (reflected, not taken from app.models), so it
                              also works before/after migrations; IDs/FKs untouched
    db/pg_dump.sql            optional, only with --pg-dump and pg_dump on PATH (Postgres only)
    storage/<bucket>/<path>   every photo referenced by contracts.photo_path and every original
                              client workbook referenced by import_sessions (archived_file pointer)

Exit code 2 means the zip was written but some Storage files failed to download (see manifest).
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import io
import json
import os
import shutil
import subprocess
import sys
import uuid
import zipfile
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any

from sqlalchemy import MetaData, Table, inspect, select
from sqlalchemy.engine import Connection, URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services.import_archive import archived_file_from_session


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (Decimal, uuid.UUID)):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    raise TypeError(f"Unserializable {type(value)!r}")


def _csv_cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=_json_default)
    if isinstance(value, (datetime, date, Decimal, Enum, uuid.UUID)):
        return _json_default(value)
    return value


def _reflect_tables(sync_conn: Connection) -> list[Table]:
    # resolve_fks=False: FKs may point outside the default schema (e.g. auth.users).
    metadata = MetaData()
    return [
        Table(name, metadata, autoload_with=sync_conn, resolve_fks=False)
        for name in sorted(inspect(sync_conn).get_table_names())
    ]


async def dump_tables(database_url: str) -> dict[str, list[dict[str, Any]]]:
    engine = create_async_engine(database_url, future=True)
    tables: dict[str, list[dict[str, Any]]] = {}
    try:
        async with engine.connect() as conn:
            for table in await conn.run_sync(_reflect_tables):
                pk = list(table.primary_key.columns)
                result = await conn.execute(select(table).order_by(*pk))
                tables[table.name] = [dict(row._mapping) for row in result]
    finally:
        await engine.dispose()
    return tables


def table_to_csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    if rows:
        writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        for row in rows:
            writer.writerow({k: _csv_cell(v) for k, v in row.items()})
    return buf.getvalue()


def run_pg_dump(database_url: str) -> bytes | None:
    url = make_url(database_url)
    if not url.drivername.startswith("postgresql") or not shutil.which("pg_dump"):
        return None
    if "password" in url.query:
        raise ValueError("Put the database password in the URL password field, not its query string")
    env = os.environ.copy()
    if url.password is not None:
        env["PGPASSWORD"] = url.password
    libpq_url = URL.create(
        "postgresql",
        username=url.username,
        host=url.host,
        port=url.port,
        database=url.database,
        query=url.query,
    ).render_as_string(hide_password=False)
    proc = subprocess.run(
        ["pg_dump", "--no-owner", "--no-privileges", libpq_url],
        check=True,
        capture_output=True,
        env=env,
    )
    return proc.stdout


def _storage_client():
    settings = get_settings()
    if not settings.supabase_url or not settings.supabase_service_role_key:
        return None

    from supabase import create_client

    return create_client(settings.supabase_url, settings.supabase_service_role_key).storage


def download_objects(zf: zipfile.ZipFile, objects: list[tuple[str, str]]) -> dict[str, Any]:
    """Store every (bucket, path) as storage/<bucket>/<path>; failures are reported, not raised."""
    report: dict[str, Any] = {"ok": 0, "failed": []}
    if not objects:
        return report
    storage = _storage_client()
    if storage is None:
        report["failed"] = [
            {"bucket": b, "path": p, "error": "Supabase storage not configured"} for b, p in objects
        ]
        return report

    for bucket, path in objects:
        try:
            zf.writestr(f"storage/{bucket}/{path}", storage.from_(bucket).download(path))
            report["ok"] += 1
        except Exception as exc:  # noqa: BLE001
            report["failed"].append({"bucket": bucket, "path": path, "error": str(exc)[:300]})
    return report


def build_backup(out_dir: Path, *, skip_storage: bool, pg_dump: bool) -> tuple[Path, dict[str, Any]]:
    settings = get_settings()
    created = datetime.now(timezone.utc)
    tables = asyncio.run(dump_tables(settings.database_url))
    photos = sorted(
        {
            (settings.contract_photo_bucket, r["photo_path"])
            for r in tables.get("contracts", [])
            if r.get("photo_path")
        }
    )
    import_files = sorted(
        {
            (pointer["bucket"], pointer["path"])
            for r in tables.get("import_sessions", [])
            if (pointer := archived_file_from_session(r.get("storage_path")))
        }
    )

    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    out_path = out_dir / f"billboardhub_backup_{created.strftime('%Y-%m-%d_%H%M%S')}.zip"
    manifest: dict[str, Any] = {
        "created_at": created.isoformat(),
        "database": make_url(settings.database_url).set(query={}).render_as_string(hide_password=True),
        "tables": {name: len(rows) for name, rows in tables.items()},
    }

    fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as file, zipfile.ZipFile(file, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, rows in tables.items():
            zf.writestr(
                f"db/{name}.json",
                json.dumps(rows, ensure_ascii=False, indent=1, default=_json_default),
            )
            zf.writestr(f"db/{name}.csv", table_to_csv(rows))

        if pg_dump:
            sql = run_pg_dump(settings.database_url)
            manifest["pg_dump"] = sql is not None
            if sql is not None:
                zf.writestr("db/pg_dump.sql", sql)

        if skip_storage:
            manifest["storage"] = {"skipped": True, "referenced": len(photos)}
            manifest["import_files"] = {"skipped": True, "referenced": len(import_files)}
        else:
            manifest["storage"] = {"bucket": settings.contract_photo_bucket, **download_objects(zf, photos)}
            manifest["import_files"] = download_objects(zf, import_files)

        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return out_path, manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--out-dir", default="backups", help="Output directory (default: backups/)")
    parser.add_argument("--skip-storage", action="store_true", help="Do not download photos / original files")
    parser.add_argument("--pg-dump", action="store_true", help="Also include pg_dump SQL if available")
    args = parser.parse_args(argv)

    out_path, manifest = build_backup(
        Path(args.out_dir), skip_storage=args.skip_storage, pg_dump=args.pg_dump
    )
    print(f"Wrote {out_path}")
    print(f"Tables: {json.dumps(manifest['tables'])}")
    failed = 0
    for label, key in (("Photos", "storage"), ("Original import files", "import_files")):
        report = manifest[key]
        failed += len(report.get("failed", []))
        print(
            f"{label}: ok={report.get('ok', 0)} failed={len(report.get('failed', []))} "
            f"skipped={report.get('skipped', False)}"
        )
    if args.pg_dump and not manifest["pg_dump"]:
        print("Error: pg_dump was requested but unavailable for this database", file=sys.stderr)
        return 2
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
