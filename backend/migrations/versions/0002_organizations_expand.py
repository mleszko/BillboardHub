"""organizations expand: organizations, members, invites + nullable organization_id on tenant tables

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-29 18:37:24.759215

Expand-only (no data change, nullable tenant keys). Also works on databases initialized by
create_all. PostgreSQL access to app data goes through FastAPI, not the public Data API.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

revision: str = '0002'
down_revision: str | None = '0001'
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

_NO_ARCHIVE = "organization_id <> '00000000-0000-0000-0000-000000000000'"


def _role_type(table_name: str) -> sa.Enum:
    return sa.Enum(
        'admin', 'member', 'viewer',
        name=f'ck_{table_name}_role', native_enum=False, create_constraint=True, length=20,
    )


def _inspector() -> sa.Inspector | None:
    # `alembic upgrade --sql` has no live connection: render everything as if absent.
    return None if context.is_offline_mode() else sa.inspect(op.get_bind())


def _has_table(insp: sa.Inspector | None, table_name: str) -> bool:
    return insp is not None and insp.has_table(table_name)


def upgrade() -> None:
    insp = _inspector()

    if not _has_table(insp, 'organizations'):
        op.create_table('organizations',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id')
        )

    if not _has_table(insp, 'organization_invites'):
        op.create_table('organization_invites',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('organization_id', sa.String(length=36), nullable=False),
        sa.Column('email', sa.String(length=320), nullable=False),
        sa.Column('role', _role_type('organization_invites'), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('accepted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_by_user_id', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_NO_ARCHIVE, name='ck_organization_invites_no_archive'),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
        )
        op.create_index('ix_organization_invites_email', 'organization_invites', ['email'], unique=False)
        op.create_index('ix_organization_invites_organization_id', 'organization_invites', ['organization_id'], unique=False)
        op.create_index('ix_organization_invites_token_hash', 'organization_invites', ['token_hash'], unique=True)

    if not _has_table(insp, 'organization_members'):
        op.create_table('organization_members',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('organization_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=64), nullable=False),
        sa.Column('role', _role_type('organization_members'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_NO_ARCHIVE, name='ck_organization_members_no_archive'),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id', name='uq_organization_members_user_id')
        )
        op.create_index('ix_organization_members_organization_id', 'organization_members', ['organization_id'], unique=False)

    if op.get_bind().dialect.name == 'postgresql':
        for table in ('organization_members', 'organization_invites'):
            name = f'ck_{table}_no_archive'
            if insp and _has_table(insp, table) and name not in {c['name'] for c in insp.get_check_constraints(table)}:
                op.create_check_constraint(name, table, _NO_ARCHIVE)
        protected = (*TENANT_TABLES, 'profiles', 'organizations', 'organization_members', 'organization_invites')
        for table in (*protected, 'alembic_version'):
            op.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')

    for table_name in TENANT_TABLES:
        columns = {c['name'] for c in insp.get_columns(table_name)} if insp else set()
        if 'organization_id' not in columns:
            # Inline named FK works for ADD COLUMN on both Postgres and SQLite (no table rebuild).
            op.execute(
                f'ALTER TABLE {table_name} ADD COLUMN organization_id VARCHAR(36) '
                f'CONSTRAINT fk_{table_name}_organization_id REFERENCES organizations (id)'
            )
        indexes = {i['name'] for i in insp.get_indexes(table_name)} if insp else set()
        if f'ix_{table_name}_organization_id' not in indexes:
            op.create_index(f'ix_{table_name}_organization_id', table_name, ['organization_id'], unique=False)


def downgrade() -> None:
    for table_name in reversed(TENANT_TABLES):
        with op.batch_alter_table(table_name, schema=None) as batch_op:
            batch_op.drop_index(f'ix_{table_name}_organization_id')
            if op.get_bind().dialect.name != 'sqlite':
                batch_op.drop_constraint(f'fk_{table_name}_organization_id', type_='foreignkey')
            batch_op.drop_column('organization_id')

    op.drop_index('ix_organization_members_organization_id', table_name='organization_members')
    op.drop_table('organization_members')
    op.drop_index('ix_organization_invites_token_hash', table_name='organization_invites')
    op.drop_index('ix_organization_invites_organization_id', table_name='organization_invites')
    op.drop_index('ix_organization_invites_email', table_name='organization_invites')
    op.drop_table('organization_invites')
    op.drop_table('organizations')
