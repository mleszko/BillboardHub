"""Keep the client's original upload in a private Supabase Storage bucket.

The importer stores only parsed rows, so without this the uploaded workbook is lost.
Archiving is best effort: it never raises and never blocks or fails an import.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import unicodedata
from pathlib import PurePosixPath
from typing import Any

from supabase import create_client

from app.core.config import get_settings

logger = logging.getLogger("uvicorn.error")

# Key added to the JSON kept in ImportSession.storage_path; other readers ignore it.
ARCHIVED_FILE_KEY = "archived_file"

_CONTENT_TYPES = {
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".csv": "text/csv",
}


def _safe_segment(value: str, fallback: str) -> str:
    # Storage object keys must stay ASCII-safe; the real name is kept in the pointer.
    ascii_value = unicodedata.normalize("NFKD", value.replace("ł", "l").replace("Ł", "L"))
    ascii_value = ascii_value.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_value).strip("._")[:120] or fallback


def archive_object_path(owner_user_id: str, file_name: str, sha256: str) -> str:
    """Content-addressed key, so uploading the same file again is idempotent."""
    return f"{_safe_segment(owner_user_id, 'owner')}/{sha256[:16]}_{_safe_segment(file_name, 'upload')}"


def archived_file_from_session(storage_path: str | None) -> dict[str, Any] | None:
    """Return the archive pointer stored in an ImportSession.storage_path JSON, if any."""
    if not storage_path:
        return None
    try:
        pointer = json.loads(storage_path).get(ARCHIVED_FILE_KEY)
    except (ValueError, AttributeError):
        return None
    if isinstance(pointer, dict) and pointer.get("bucket") and pointer.get("path"):
        return pointer
    return None


def _storage():
    settings = get_settings()
    return create_client(settings.supabase_url, settings.supabase_service_role_key).storage


def _is_configured() -> bool:
    settings = get_settings()
    return bool(settings.supabase_url and settings.supabase_service_role_key)


def _upload(bucket: str, path: str, file_bytes: bytes, content_type: str) -> None:
    _storage().from_(bucket).upload(path, file_bytes, {"content-type": content_type, "upsert": "true"})


def download_archived_file(bucket: str, path: str) -> bytes:
    if not _is_configured():
        raise RuntimeError("Supabase storage is not configured (SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY).")
    return _storage().from_(bucket).download(path)


async def archive_uploaded_file(owner_user_id: str, file_name: str, file_bytes: bytes) -> dict[str, Any] | None:
    """Upload the original file and return a pointer to store with the import session.

    Returns None (and the import carries on) when storage is not configured or the upload fails.
    """
    if not file_bytes or not _is_configured():
        return None

    bucket = get_settings().import_archive_bucket
    sha256 = hashlib.sha256(file_bytes).hexdigest()
    path = archive_object_path(owner_user_id, file_name, sha256)
    content_type = _CONTENT_TYPES.get(PurePosixPath(file_name).suffix.lower(), "application/octet-stream")
    try:
        await asyncio.to_thread(_upload, bucket, path, file_bytes, content_type)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "import_archive_failed bucket=%s path=%s error=%s (the private bucket must exist; import continues)",
            bucket,
            path,
            str(exc)[:300],
        )
        return None

    logger.info("import_archive_saved bucket=%s path=%s size=%d", bucket, path, len(file_bytes))
    return {
        "bucket": bucket,
        "path": path,
        "sha256": sha256,
        "size": len(file_bytes),
        "file_name": file_name,
    }
