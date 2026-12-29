"""Test isolation: SQLite file DB + disable external LLM for deterministic imports."""

from __future__ import annotations

import os
from pathlib import Path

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
