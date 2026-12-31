"""Persist one opt-in hypothetical location assessment per contract."""

from alembic import context, op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    offline = context.is_offline_mode()
    inspector = None if offline else sa.inspect(op.get_bind())
    if offline or "uq_contracts_id_organization_id" not in {
        i["name"] for i in inspector.get_indexes("contracts")
    }:
        op.create_index("uq_contracts_id_organization_id", "contracts", ["id", "organization_id"], unique=True)
    # SQLite startup may have already created the new table from ORM metadata.
    if offline or not inspector.has_table("contract_location_assessments"):
        op.create_table(
            "contract_location_assessments",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("contract_id", sa.String(36), nullable=False),
            sa.Column("organization_id", sa.String(36), nullable=False),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("input_fingerprint", sa.String(64), nullable=False),
            sa.Column("method_version", sa.String(100), nullable=False),
            sa.Column("model", sa.String(100), nullable=True),
            sa.Column("generated_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("daily_impressions_low", sa.Float(), nullable=True),
            sa.Column("daily_impressions_high", sa.Float(), nullable=True),
            sa.Column("location_score", sa.Float(), nullable=True),
            sa.Column("reasoning", sa.Text(), nullable=True),
            sa.Column("assumptions", sa.JSON(), nullable=False),
            sa.Column("missing_data", sa.JSON(), nullable=False),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("contract_id", name="uq_contract_location_assessments_contract"),
            sa.ForeignKeyConstraint(
                ["contract_id", "organization_id"], ["contracts.id", "contracts.organization_id"],
                ondelete="CASCADE", name="fk_location_assessment_contract_tenant",
            ),
            sa.ForeignKeyConstraint(
                ["organization_id"], ["organizations.id"], ondelete="CASCADE",
                name="fk_location_assessment_organization",
            ),
            sa.CheckConstraint("status IN ('pending', 'ready', 'failed')", name="ck_location_assessment_status"),
        )
        op.create_index("ix_contract_location_assessments_organization_id",
                        "contract_location_assessments", ["organization_id"])
    if op.get_context().dialect.name == "postgresql":
        # Backend DB role only. Intentionally no public/anon/authenticated policies.
        op.execute("ALTER TABLE contract_location_assessments ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("contract_location_assessments")
    op.drop_index("uq_contracts_id_organization_id", table_name="contracts")
