from collections.abc import AsyncGenerator

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.models import Base

settings = get_settings()
engine = create_async_engine(settings.database_url, future=True, echo=False)
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

_CONTRACT_ALTER_COLUMNS: tuple[tuple[str, str], ...] = (
    ("surface_size", "VARCHAR(120)"),
    ("service_provider", "TEXT"),
    ("service_date_text", "TEXT"),
    ("contact_person", "VARCHAR(255)"),
    ("contact_phone", "VARCHAR(64)"),
    ("contact_email", "VARCHAR(255)"),
    ("total_contract_value_net", "NUMERIC(14, 2)"),
    ("asset_name", "VARCHAR(255)"),
    ("investment_name", "VARCHAR(255)"),
    ("gps_coordinates_raw", "VARCHAR(255)"),
    ("geocode_provider", "VARCHAR(100)"),
    ("geocode_confirmed_by", "VARCHAR(64)"),
    ("geocode_confirmed_at", "TIMESTAMP WITH TIME ZONE"),
    ("geocode_city", "VARCHAR(120)"),
    ("geocode_address", "VARCHAR(255)"),
    ("photo_path", "TEXT"),
    ("photo_url", "TEXT"),
    ("photo_updated_at", "TIMESTAMP WITH TIME ZONE"),
)


def _ensure_contract_columns(sync_conn) -> None:
    """Add columns missing from older local SQLite DBs (create_all does not ALTER)."""
    insp = inspect(sync_conn)
    existing = {c["name"] for c in insp.get_columns("contracts")}
    for col_name, ddl in _CONTRACT_ALTER_COLUMNS:
        if col_name not in existing:
            sync_conn.execute(text(f'ALTER TABLE contracts ADD COLUMN "{col_name}" {ddl}'))


# Tenant tables that got a nullable organization_id (Alembic 0002). Keep in sync with
# backend/migrations/versions/0002_organizations_expand.py.
ORGANIZATION_SCOPED_TABLES: tuple[str, ...] = (
    "contracts",
    "contract_custom_columns",
    "contract_custom_values",
    "import_sessions",
    "import_column_mappings",
    "import_rows",
    "hubert_conversations",
    "hubert_messages",
)


def _ensure_organization_columns(sync_conn) -> None:
    """Add nullable organization_id (+ named FK and index) to tables created before organizations.

    Mirrors Alembic revision 0002 (same names), so either path may run first on an existing DB.
    Runs after create_all, which already created the `organizations` table.
    """
    insp = inspect(sync_conn)
    for table_name in ORGANIZATION_SCOPED_TABLES:
        if not insp.has_table(table_name):
            continue
        columns = {c["name"] for c in insp.get_columns(table_name)}
        if "organization_id" not in columns:
            sync_conn.execute(
                text(
                    f"ALTER TABLE {table_name} ADD COLUMN organization_id VARCHAR(36) "
                    f"CONSTRAINT fk_{table_name}_organization_id REFERENCES organizations (id)"
                )
            )
        index_name = f"ix_{table_name}_organization_id"
        if index_name not in {i["name"] for i in insp.get_indexes(table_name)}:
            sync_conn.execute(
                text(f"CREATE INDEX IF NOT EXISTS {index_name} ON {table_name} (organization_id)")
            )


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session


async def init_db() -> None:
    async with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            # DEV and PROD can point at the same database. Never migrate PostgreSQL on boot.
            protected = await conn.scalars(
                text("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = current_schema() AND rowsecurity")
            )
            missing = set(Base.metadata.tables) - set(protected)
            if missing:
                raise RuntimeError(
                    "PostgreSQL requires Alembic 0002 before startup. Missing tables or RLS: "
                    + ", ".join(sorted(missing))
                )
            return
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_ensure_contract_columns)
        await conn.run_sync(_ensure_organization_columns)
        # Composite tenant FK for assessments, including older local databases.
        await conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_contracts_id_organization_id "
            "ON contracts (id, organization_id)"
        ))
