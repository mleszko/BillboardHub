"""organizations enforce: organization_id NOT NULL on tenant tables

Revision ID: 0003
Revises: 0002
Create Date: 2027-01-05 10:00:00.000000

Contract step of expand/contract. Order (see DATABASE_SCHEMA.md 3.11 / backend/scripts/README.md):
  1. backup, 2. `python -m scripts.backfill_organizations --apply`,
  3. deploy the org-scoped backend (it always writes organization_id), 4. `alembic upgrade 0003`.
Refuses to run while any tenant row still has organization_id IS NULL, instead of failing halfway
with a constraint error. Not part of the startup ALTER path (`app.core.database.init_db`) on purpose.

Note: the ORM models keep `nullable=True` (tests/scripts create schemas via create_all with
legacy rows), so `alembic check` reports nullability drift on these 8 columns after this revision.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

revision: str = '0003'
down_revision: str | None = '0002'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Keep in sync with app.core.database.ORGANIZATION_SCOPED_TABLES.
TENANT_TABLES = (
    'contracts',
    'contract_custom_columns',
    'contract_custom_values',
    'import_sessions',
    'import_column_mappings',
    'import_rows',
    'hubert_conversations',
    'hubert_messages',
)


def _null_counts() -> dict[str, int]:
    bind = op.get_bind()
    counts: dict[str, int] = {}
    for table_name in TENANT_TABLES:
        count = bind.execute(
            sa.text(f'SELECT COUNT(*) FROM {table_name} WHERE organization_id IS NULL')
        ).scalar_one()
        if count:
            counts[table_name] = int(count)
    return counts


def _set_nullable(nullable: bool) -> None:
    for table_name in TENANT_TABLES:
        # Batch mode rebuilds the table on SQLite; on Postgres it is a plain ALTER COLUMN.
        with op.batch_alter_table(table_name, schema=None) as batch_op:
            batch_op.alter_column(
                'organization_id',
                existing_type=sa.String(length=36),
                nullable=nullable,
            )


def upgrade() -> None:
    # `alembic upgrade --sql` has no connection, so the NULL check only runs online.
    if not context.is_offline_mode():
        remaining = _null_counts()
        if remaining:
            details = ', '.join(f'{name}={count}' for name, count in remaining.items())
            raise RuntimeError(
                'Cannot enforce organization_id NOT NULL: rows without organization remain '
                f'({details}). Run `python -m scripts.backfill_organizations --apply` first, '
                'then re-run `alembic upgrade 0003`.'
            )
    _set_nullable(False)


def downgrade() -> None:
    _set_nullable(True)
