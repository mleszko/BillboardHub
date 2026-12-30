"""Add service information to contracts.

Revision ID: 0004
Revises: 0003
"""

from alembic import context, op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Local SQLite startup may already have added these columns.
    existing = set() if context.is_offline_mode() else {
        c["name"] for c in sa.inspect(op.get_bind()).get_columns("contracts")
    }
    for name in ("service_provider", "service_date_text"):
        if name not in existing:
            op.add_column("contracts", sa.Column(name, sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("contracts", "service_date_text")
    op.drop_column("contracts", "service_provider")
