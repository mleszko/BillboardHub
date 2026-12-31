"""Geocoding provenance and backend-only shared cache/rate state."""

from alembic import context, op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    offline = context.is_offline_mode()
    inspector = None if offline else sa.inspect(op.get_bind())
    columns = set() if offline else {c["name"] for c in inspector.get_columns("contracts")}
    for column in (
        sa.Column("geocode_provider", sa.String(100)),
        sa.Column("geocode_confirmed_by", sa.String(64)),
        sa.Column("geocode_confirmed_at", sa.DateTime(timezone=True)),
        sa.Column("geocode_city", sa.String(120)),
        sa.Column("geocode_address", sa.String(255)),
    ):
        if column.name not in columns:
            op.add_column("contracts", column)
    if offline or not inspector.has_table("geocode_rate"):
        op.create_table(
            "geocode_rate",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("last_request", sa.Float(), nullable=False),
        )
    if offline or not inspector.has_table("geocode_cache"):
        op.create_table(
            "geocode_cache",
            sa.Column("key", sa.String(64), primary_key=True),
            sa.Column("expires_at", sa.Float(), nullable=False),
            sa.Column("candidates", sa.JSON(), nullable=False),
        )
    if op.get_context().dialect.name == "postgresql":
        op.execute("ALTER TABLE geocode_rate ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE geocode_cache ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("geocode_cache")
    op.drop_table("geocode_rate")
    for name in ("geocode_address", "geocode_city", "geocode_confirmed_at",
                 "geocode_confirmed_by", "geocode_provider"):
        op.drop_column("contracts", name)
