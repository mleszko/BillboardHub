"""baseline schema (state of main before organizations; created by create_all + ad-hoc ALTERs)

Existing deployments must NOT run this: `alembic stamp 0001` marks them as already at baseline.

Revision ID: 0001
Revises:
Create Date: 2026-12-29 18:35:58.743928
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0001'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ENUM_TYPES = (
    'appmode',
    'billboardtype',
    'contractstatus',
    'customcolumnoutputtype',
    'customcolumnvaluestatus',
    'importrowstatus',
    'importstatus',
)


def upgrade() -> None:
    op.create_table('contract_custom_columns',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('owner_user_id', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('prompt_template', sa.Text(), nullable=False),
    sa.Column('output_type', sa.Enum('text', 'number', name='customcolumnoutputtype'), nullable=False),
    sa.Column('is_active', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('contract_custom_columns', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_contract_custom_columns_owner_user_id'), ['owner_user_id'], unique=False)

    op.create_table('contracts',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('owner_user_id', sa.String(length=64), nullable=False),
    sa.Column('source_file_name', sa.String(length=255), nullable=True),
    sa.Column('source_row_number', sa.Integer(), nullable=True),
    sa.Column('contract_number', sa.String(length=120), nullable=True),
    sa.Column('advertiser_name', sa.String(length=255), nullable=False),
    sa.Column('investment_name', sa.String(length=255), nullable=True),
    sa.Column('property_owner_name', sa.String(length=255), nullable=True),
    sa.Column('billboard_code', sa.String(length=120), nullable=True),
    sa.Column('asset_name', sa.String(length=255), nullable=True),
    sa.Column('billboard_type', sa.Enum('classic', 'citylight', 'led', 'backlight', 'other', name='billboardtype'), nullable=False),
    sa.Column('location_address', sa.String(length=255), nullable=True),
    sa.Column('city', sa.String(length=120), nullable=True),
    sa.Column('latitude', sa.Numeric(precision=9, scale=6), nullable=True),
    sa.Column('longitude', sa.Numeric(precision=9, scale=6), nullable=True),
    sa.Column('gps_coordinates_raw', sa.String(length=255), nullable=True),
    sa.Column('start_date', sa.Date(), nullable=True),
    sa.Column('expiry_date', sa.Date(), nullable=False),
    sa.Column('monthly_rent_net', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('monthly_rent_gross', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('total_contract_value_net', sa.Numeric(precision=14, scale=2), nullable=True),
    sa.Column('currency', sa.String(length=10), nullable=False),
    sa.Column('vat_rate', sa.Numeric(precision=5, scale=2), nullable=True),
    sa.Column('surface_size', sa.String(length=120), nullable=True),
    sa.Column('contact_person', sa.String(length=255), nullable=True),
    sa.Column('contact_phone', sa.String(length=64), nullable=True),
    sa.Column('contact_email', sa.String(length=255), nullable=True),
    sa.Column('contract_status', sa.Enum('draft', 'active', 'expiring_soon', 'expired', 'terminated', name='contractstatus'), nullable=False),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('photo_path', sa.Text(), nullable=True),
    sa.Column('photo_url', sa.Text(), nullable=True),
    sa.Column('photo_updated_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('contracts', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_contracts_expiry_date'), ['expiry_date'], unique=False)
        batch_op.create_index(batch_op.f('ix_contracts_owner_user_id'), ['owner_user_id'], unique=False)

    op.create_table('hubert_conversations',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('owner_user_id', sa.String(length=64), nullable=False),
    sa.Column('mode', sa.Enum('auth', 'demo', name='appmode'), nullable=False),
    sa.Column('title', sa.String(length=255), nullable=True),
    sa.Column('system_prompt_version', sa.String(length=100), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('hubert_conversations', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_hubert_conversations_owner_user_id'), ['owner_user_id'], unique=False)

    op.create_table('import_sessions',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('owner_user_id', sa.String(length=64), nullable=False),
    sa.Column('original_file_name', sa.String(length=255), nullable=False),
    sa.Column('file_type', sa.String(length=20), nullable=False),
    sa.Column('storage_path', sa.Text(), nullable=True),
    sa.Column('status', sa.Enum('uploaded', 'mapped', 'confirmed', 'processing', 'completed', 'failed', 'cancelled', name='importstatus'), nullable=False),
    sa.Column('total_rows', sa.Integer(), nullable=False),
    sa.Column('valid_rows', sa.Integer(), nullable=False),
    sa.Column('invalid_rows', sa.Integer(), nullable=False),
    sa.Column('imported_rows', sa.Integer(), nullable=False),
    sa.Column('llm_model', sa.String(length=100), nullable=True),
    sa.Column('llm_prompt_version', sa.String(length=100), nullable=True),
    sa.Column('error_message', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('import_sessions', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_import_sessions_owner_user_id'), ['owner_user_id'], unique=False)

    op.create_table('profiles',
    sa.Column('user_id', sa.String(length=64), nullable=False),
    sa.Column('email', sa.String(length=320), nullable=False),
    sa.Column('full_name', sa.String(length=200), nullable=True),
    sa.Column('company_name', sa.String(length=200), nullable=True),
    # appmode is already created with hubert_conversations; don't CREATE TYPE twice on Postgres.
    sa.Column('preferred_mode', postgresql.ENUM('auth', 'demo', name='appmode', create_type=False), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('user_id')
    )
    with op.batch_alter_table('profiles', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_profiles_email'), ['email'], unique=False)

    op.create_table('contract_custom_values',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('owner_user_id', sa.String(length=64), nullable=False),
    sa.Column('contract_id', sa.String(length=36), nullable=False),
    sa.Column('column_id', sa.String(length=36), nullable=False),
    sa.Column('value_text', sa.Text(), nullable=True),
    sa.Column('value_number', sa.Numeric(precision=14, scale=4), nullable=True),
    sa.Column('value_json', sa.JSON(), nullable=True),
    sa.Column('status', sa.Enum('pending', 'computed', 'failed', name='customcolumnvaluestatus'), nullable=False),
    sa.Column('error_message', sa.Text(), nullable=True),
    sa.Column('computed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['column_id'], ['contract_custom_columns.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['contract_id'], ['contracts.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('contract_id', 'column_id', name='uq_contract_custom_value')
    )
    with op.batch_alter_table('contract_custom_values', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_contract_custom_values_column_id'), ['column_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_contract_custom_values_contract_id'), ['contract_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_contract_custom_values_owner_user_id'), ['owner_user_id'], unique=False)

    op.create_table('hubert_messages',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('conversation_id', sa.String(length=36), nullable=False),
    sa.Column('owner_user_id', sa.String(length=64), nullable=False),
    sa.Column('role', sa.String(length=20), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('token_usage_input', sa.Integer(), nullable=True),
    sa.Column('token_usage_output', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['conversation_id'], ['hubert_conversations.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('hubert_messages', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_hubert_messages_conversation_id'), ['conversation_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_hubert_messages_owner_user_id'), ['owner_user_id'], unique=False)

    op.create_table('import_column_mappings',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('import_session_id', sa.String(length=36), nullable=False),
    sa.Column('owner_user_id', sa.String(length=64), nullable=False),
    sa.Column('source_column_name', sa.String(length=255), nullable=False),
    sa.Column('target_field_name', sa.String(length=120), nullable=True),
    sa.Column('guessed_confidence', sa.Numeric(precision=5, scale=4), nullable=True),
    sa.Column('guessed_rationale', sa.Text(), nullable=True),
    sa.Column('transform_hint', sa.String(length=100), nullable=True),
    sa.Column('is_required_target', sa.Boolean(), nullable=False),
    sa.Column('confirmed_by_user', sa.Boolean(), nullable=False),
    sa.Column('user_override', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['import_session_id'], ['import_sessions.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('import_column_mappings', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_import_column_mappings_import_session_id'), ['import_session_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_import_column_mappings_owner_user_id'), ['owner_user_id'], unique=False)

    op.create_table('import_rows',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('import_session_id', sa.String(length=36), nullable=False),
    sa.Column('owner_user_id', sa.String(length=64), nullable=False),
    sa.Column('source_row_number', sa.Integer(), nullable=False),
    sa.Column('raw_payload', sa.JSON(), nullable=False),
    sa.Column('normalized_payload', sa.JSON(), nullable=True),
    sa.Column('validation_errors', sa.JSON(), nullable=True),
    sa.Column('status', sa.Enum('pending', 'valid', 'invalid', 'imported', name='importrowstatus'), nullable=False),
    sa.Column('contract_id', sa.String(length=36), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['contract_id'], ['contracts.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['import_session_id'], ['import_sessions.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('import_rows', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_import_rows_import_session_id'), ['import_session_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_import_rows_owner_user_id'), ['owner_user_id'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('import_rows', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_import_rows_owner_user_id'))
        batch_op.drop_index(batch_op.f('ix_import_rows_import_session_id'))

    op.drop_table('import_rows')
    with op.batch_alter_table('import_column_mappings', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_import_column_mappings_owner_user_id'))
        batch_op.drop_index(batch_op.f('ix_import_column_mappings_import_session_id'))

    op.drop_table('import_column_mappings')
    with op.batch_alter_table('hubert_messages', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_hubert_messages_owner_user_id'))
        batch_op.drop_index(batch_op.f('ix_hubert_messages_conversation_id'))

    op.drop_table('hubert_messages')
    with op.batch_alter_table('contract_custom_values', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_contract_custom_values_owner_user_id'))
        batch_op.drop_index(batch_op.f('ix_contract_custom_values_contract_id'))
        batch_op.drop_index(batch_op.f('ix_contract_custom_values_column_id'))

    op.drop_table('contract_custom_values')
    with op.batch_alter_table('profiles', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_profiles_email'))

    op.drop_table('profiles')
    with op.batch_alter_table('import_sessions', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_import_sessions_owner_user_id'))

    op.drop_table('import_sessions')
    with op.batch_alter_table('hubert_conversations', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_hubert_conversations_owner_user_id'))

    op.drop_table('hubert_conversations')
    with op.batch_alter_table('contracts', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_contracts_owner_user_id'))
        batch_op.drop_index(batch_op.f('ix_contracts_expiry_date'))

    op.drop_table('contracts')
    with op.batch_alter_table('contract_custom_columns', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_contract_custom_columns_owner_user_id'))

    op.drop_table('contract_custom_columns')
    for enum_name in _ENUM_TYPES:
        sa.Enum(name=enum_name).drop(op.get_bind(), checkfirst=True)
