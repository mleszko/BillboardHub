from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import uuid4

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, Enum as SQLEnum, Float, ForeignKey, ForeignKeyConstraint, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.dialects.sqlite import JSON as SQLiteJSON
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


def _uuid_str() -> str:
    return str(uuid4())


class ContractStatus(str, Enum):
    draft = "draft"
    active = "active"
    expiring_soon = "expiring_soon"
    expired = "expired"
    terminated = "terminated"


class BillboardType(str, Enum):
    classic = "classic"
    citylight = "citylight"
    led = "led"
    backlight = "backlight"
    other = "other"


class ImportStatus(str, Enum):
    uploaded = "uploaded"
    mapped = "mapped"
    confirmed = "confirmed"
    processing = "processing"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"


class ImportRowStatus(str, Enum):
    pending = "pending"
    valid = "valid"
    invalid = "invalid"
    imported = "imported"


class AppMode(str, Enum):
    auth = "auth"
    demo = "demo"


class CustomColumnOutputType(str, Enum):
    text = "text"
    number = "number"


class CustomColumnValueStatus(str, Enum):
    pending = "pending"
    computed = "computed"
    failed = "failed"


class OrgRole(str, Enum):
    admin = "admin"
    member = "member"
    viewer = "viewer"


# Reserved for legacy rows excluded from the customer migration. Never grant access.
ARCHIVE_ORGANIZATION_ID = "00000000-0000-0000-0000-000000000000"


def _org_role_column(table_name: str) -> Mapped[OrgRole]:
    # Stored as VARCHAR + CHECK (not a native PG enum) so adding roles later needs no ALTER TYPE.
    return mapped_column(
        SQLEnum(OrgRole, native_enum=False, length=20, create_constraint=True, name=f"ck_{table_name}_role"),
        default=OrgRole.member,
        nullable=False,
    )


def _organization_fk(table_name: str) -> Mapped[str]:
    return mapped_column(
        String(36),
        ForeignKey("organizations.id", name=f"fk_{table_name}_organization_id"),
        nullable=False,
        index=True,
    )


class Profile(Base):
    __tablename__ = "profiles"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False, index=True)
    full_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    company_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    preferred_mode: Mapped[AppMode] = mapped_column(SQLEnum(AppMode), default=AppMode.auth, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)


class OrganizationMember(Base):
    __tablename__ = "organization_members"
    # v1: one organization per user (drop this constraint to allow several later).
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_organization_members_user_id"),
        CheckConstraint(
            f"organization_id <> '{ARCHIVE_ORGANIZATION_ID}'", name="ck_organization_members_no_archive"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    organization_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[OrgRole] = _org_role_column("organization_members")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)


class OrganizationInvite(Base):
    __tablename__ = "organization_invites"
    __table_args__ = (
        CheckConstraint(
            f"organization_id <> '{ARCHIVE_ORGANIZATION_ID}'", name="ck_organization_invites_no_archive"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    organization_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    email: Mapped[str] = mapped_column(String(320), nullable=False, index=True)
    role: Mapped[OrgRole] = _org_role_column("organization_invites")
    # SHA-256 hex of the invite token; the plain token is only ever sent to the invitee.
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)


class Contract(Base):
    __tablename__ = "contracts"
    __table_args__ = (Index("uq_contracts_id_organization_id", "id", "organization_id", unique=True),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    organization_id: Mapped[str] = _organization_fk("contracts")
    source_file_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_row_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    contract_number: Mapped[str | None] = mapped_column(String(120), nullable=True)
    advertiser_name: Mapped[str] = mapped_column(String(255), nullable=False)
    investment_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    property_owner_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    billboard_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    asset_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    billboard_type: Mapped[BillboardType] = mapped_column(SQLEnum(BillboardType), default=BillboardType.other, nullable=False)
    location_address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    city: Mapped[str | None] = mapped_column(String(120), nullable=True)
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6), nullable=True)
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6), nullable=True)
    gps_coordinates_raw: Mapped[str | None] = mapped_column(String(255), nullable=True)
    geocode_provider: Mapped[str | None] = mapped_column(String(100), nullable=True)
    geocode_confirmed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    geocode_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    geocode_city: Mapped[str | None] = mapped_column(String(120), nullable=True)
    geocode_address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    expiry_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    monthly_rent_net: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    monthly_rent_gross: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    total_contract_value_net: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    currency: Mapped[str] = mapped_column(String(10), default="PLN", nullable=False)
    vat_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    surface_size: Mapped[str | None] = mapped_column(String(120), nullable=True)
    service_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    service_date_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    contact_person: Mapped[str | None] = mapped_column(String(255), nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    contact_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    contract_status: Mapped[ContractStatus] = mapped_column(SQLEnum(ContractStatus), default=ContractStatus.draft, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    photo_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    photo_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    photo_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )
    custom_values: Mapped[list["ContractCustomValue"]] = relationship(
        back_populates="contract", cascade="all, delete-orphan"
    )


class GeocodeRate(Base):
    __tablename__ = "geocode_rate"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    last_request: Mapped[float] = mapped_column(Float, nullable=False)


class GeocodeCache(Base):
    __tablename__ = "geocode_cache"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[float] = mapped_column(Float, nullable=False)
    candidates: Mapped[list[dict[str, Any]]] = mapped_column(SQLiteJSON, nullable=False)


class ContractLocationAssessment(Base):
    __tablename__ = "contract_location_assessments"
    __table_args__ = (
        UniqueConstraint("contract_id", name="uq_contract_location_assessments_contract"),
        ForeignKeyConstraint(
            ["contract_id", "organization_id"], ["contracts.id", "contracts.organization_id"],
            ondelete="CASCADE", name="fk_location_assessment_contract_tenant",
        ),
        CheckConstraint("status IN ('pending', 'ready', 'failed')", name="ck_location_assessment_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    contract_id: Mapped[str] = mapped_column(String(36), nullable=False)
    organization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("organizations.id", ondelete="CASCADE",
                               name="fk_location_assessment_organization"),
        nullable=False, index=True,
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    input_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    method_version: Mapped[str] = mapped_column(String(100), nullable=False)
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    daily_impressions_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    daily_impressions_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    location_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    reasoning: Mapped[str | None] = mapped_column(Text, nullable=True)
    assumptions: Mapped[list[str]] = mapped_column(SQLiteJSON, nullable=False, default=list)
    missing_data: Mapped[list[str]] = mapped_column(SQLiteJSON, nullable=False, default=list)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)


class ContractCustomColumn(Base):
    __tablename__ = "contract_custom_columns"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    organization_id: Mapped[str] = _organization_fk("contract_custom_columns")
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    prompt_template: Mapped[str] = mapped_column(Text, nullable=False)
    output_type: Mapped[CustomColumnOutputType] = mapped_column(
        SQLEnum(CustomColumnOutputType), default=CustomColumnOutputType.text, nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )
    values: Mapped[list["ContractCustomValue"]] = relationship(
        back_populates="column", cascade="all, delete-orphan"
    )


class ContractCustomValue(Base):
    __tablename__ = "contract_custom_values"
    __table_args__ = (UniqueConstraint("contract_id", "column_id", name="uq_contract_custom_value"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    organization_id: Mapped[str] = _organization_fk("contract_custom_values")
    contract_id: Mapped[str] = mapped_column(ForeignKey("contracts.id", ondelete="CASCADE"), nullable=False, index=True)
    column_id: Mapped[str] = mapped_column(
        ForeignKey("contract_custom_columns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    value_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    value_number: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    value_json: Mapped[dict[str, Any] | None] = mapped_column(SQLiteJSON, nullable=True)
    status: Mapped[CustomColumnValueStatus] = mapped_column(
        SQLEnum(CustomColumnValueStatus), default=CustomColumnValueStatus.pending, nullable=False
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    computed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    contract: Mapped[Contract] = relationship(back_populates="custom_values")
    column: Mapped[ContractCustomColumn] = relationship(back_populates="values")


class ImportSession(Base):
    __tablename__ = "import_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    organization_id: Mapped[str] = _organization_fk("import_sessions")
    original_file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    file_type: Mapped[str] = mapped_column(String(20), nullable=False)
    storage_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[ImportStatus] = mapped_column(SQLEnum(ImportStatus), default=ImportStatus.uploaded, nullable=False)
    total_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    valid_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    invalid_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    imported_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    llm_model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    llm_prompt_version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    mappings: Mapped[list["ImportColumnMapping"]] = relationship(back_populates="import_session", cascade="all, delete-orphan")
    rows: Mapped[list["ImportRow"]] = relationship(back_populates="import_session", cascade="all, delete-orphan")


class ImportColumnMapping(Base):
    __tablename__ = "import_column_mappings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    import_session_id: Mapped[str] = mapped_column(ForeignKey("import_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    organization_id: Mapped[str] = _organization_fk("import_column_mappings")
    source_column_name: Mapped[str] = mapped_column(String(255), nullable=False)
    target_field_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    guessed_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    guessed_rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    transform_hint: Mapped[str | None] = mapped_column(String(100), nullable=True)
    is_required_target: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    confirmed_by_user: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    user_override: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    import_session: Mapped[ImportSession] = relationship(back_populates="mappings")


class ImportRow(Base):
    __tablename__ = "import_rows"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    import_session_id: Mapped[str] = mapped_column(ForeignKey("import_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    organization_id: Mapped[str] = _organization_fk("import_rows")
    source_row_number: Mapped[int] = mapped_column(Integer, nullable=False)
    raw_payload: Mapped[dict[str, Any]] = mapped_column(SQLiteJSON, nullable=False)
    normalized_payload: Mapped[dict[str, Any] | None] = mapped_column(SQLiteJSON, nullable=True)
    validation_errors: Mapped[dict[str, Any] | None] = mapped_column(SQLiteJSON, nullable=True)
    status: Mapped[ImportRowStatus] = mapped_column(SQLEnum(ImportRowStatus), default=ImportRowStatus.pending, nullable=False)
    contract_id: Mapped[str | None] = mapped_column(ForeignKey("contracts.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    import_session: Mapped[ImportSession] = relationship(back_populates="rows")


class HubertConversation(Base):
    __tablename__ = "hubert_conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    organization_id: Mapped[str] = _organization_fk("hubert_conversations")
    mode: Mapped[AppMode] = mapped_column(SQLEnum(AppMode), default=AppMode.demo, nullable=False)
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    system_prompt_version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    messages: Mapped[list["HubertMessage"]] = relationship(back_populates="conversation", cascade="all, delete-orphan")


class HubertMessage(Base):
    __tablename__ = "hubert_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("hubert_conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    organization_id: Mapped[str] = _organization_fk("hubert_messages")
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    token_usage_input: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_usage_output: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)

    conversation: Mapped[HubertConversation] = relationship(back_populates="messages")
