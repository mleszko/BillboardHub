"""Export one organization to a private Storage bucket and retain its latest 12 monthly files."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from supabase import create_client

from app.core.config import get_settings
from scripts import export_client_xlsx

BUCKET = "monthly-exports"
RETAIN = 12
MONTHLY_NAME = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])\.xlsx$")


def _monthly_names(bucket, prefix: str) -> list[str]:
    names: list[str] = []
    offset = 0
    while True:
        page = bucket.list(prefix, {"limit": 1000, "offset": offset, "sortBy": {"column": "name", "order": "asc"}})
        names.extend(item["name"] for item in page if isinstance(item.get("name"), str))
        if len(page) < 1000:
            return names
        offset += len(page)


def run(org_id: str) -> None:
    try:
        org_id = str(uuid.UUID(org_id))
    except ValueError as exc:
        raise ValueError("MONTHLY_EXPORT_ORG_ID must be a valid UUID") from exc

    settings = get_settings()
    if not settings.supabase_url or not settings.supabase_service_role_key:
        raise RuntimeError("Supabase URL and service role key are required")

    storage = create_client(settings.supabase_url, settings.supabase_service_role_key).storage
    if storage.get_bucket(BUCKET).public:
        raise RuntimeError("Monthly export bucket must be private")
    bucket = storage.from_(BUCKET)
    month = datetime.now(export_client_xlsx.LOCAL_TZ).strftime("%Y-%m")
    name = f"{month}.xlsx"
    path = f"{org_id}/{name}"

    with tempfile.TemporaryDirectory(prefix="billboardhub-export-") as directory:
        result = export_client_xlsx.main(
            ["--org-id", org_id, "--out-dir", directory, "--month", month, "--require-base"]
        )
        if result != 0:
            raise RuntimeError(f"Monthly export failed with exit code {result}; nothing uploaded")
        files = list(Path(directory).glob("*.xlsx"))
        if len(files) != 1 or not zipfile.is_zipfile(files[0]):
            raise RuntimeError("Monthly export did not produce exactly one valid XLSX")
        with zipfile.ZipFile(files[0]) as workbook:
            if workbook.testzip() is not None:
                raise RuntimeError("Monthly XLSX failed its integrity check")
        data = files[0].read_bytes()

    bucket.upload(
        path,
        data,
        {"content-type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "upsert": "true"},
    )
    if hashlib.sha256(bucket.download(path)).digest() != hashlib.sha256(data).digest():
        raise RuntimeError("Uploaded monthly export failed verification; retention not applied")

    names = _monthly_names(bucket, org_id)
    monthly = sorted(n for n in names if MONTHLY_NAME.fullmatch(n))
    if name not in monthly:
        raise RuntimeError("Uploaded monthly export is missing from listing; retention not applied")
    if any(n > name for n in monthly):
        raise RuntimeError("Future-dated monthly exports found; retention not applied")
    old = monthly[:-RETAIN]
    if old:
        bucket.remove([f"{org_id}/{n}" for n in old])
        remaining = set(_monthly_names(bucket, org_id))
        if any(n in remaining for n in old) or not set(monthly[-RETAIN:]).issubset(remaining):
            raise RuntimeError("Monthly export retention could not be verified")
    print(f"Monthly export verified for {month}; retained {min(len(monthly), RETAIN)} monthly files")


def main() -> None:
    org_id = os.environ.get("MONTHLY_EXPORT_ORG_ID", "").strip()
    if not org_id:
        raise RuntimeError("MONTHLY_EXPORT_ORG_ID is required")
    run(org_id)


if __name__ == "__main__":
    main()
