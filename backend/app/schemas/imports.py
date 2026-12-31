from pydantic import BaseModel, ConfigDict, Field

from app.schemas.location_assessment import LocationAssessmentSummary


CANONICAL_FIELDS = [
    "contract_number",
    "advertiser_name",
    "property_owner_name",
    "billboard_code",
    "asset_name",
    "billboard_type",
    "surface_size",
    "location_address",
    "investment_name",
    "gps_coordinates",
    "city",
    "latitude",
    "longitude",
    "start_date",
    "expiry_date",
    "monthly_rent_net",
    "monthly_rent_gross",
    "total_contract_value_net",
    "currency",
    "vat_rate",
    "contact_person",
    "contact_phone",
    "contact_email",
    "notes",
]
REQUIRED_IMPORT_FIELDS = {"advertiser_name", "expiry_date"}


class MappingProposal(BaseModel):
    source_column_name: str
    target_field_name: str | None = None
    guessed_confidence: float = Field(ge=0.0, le=1.0)
    guessed_rationale: str
    transform_hint: str | None = None
    is_required_target: bool = False


class MappingGuessesResponse(BaseModel):
    proposals: list[MappingProposal]
    guessed_by_model: str
    prompt_version: str = "v1"
    warning: str | None = None


class ImportInspectSheet(BaseModel):
    name: str
    row_count: int
    column_count: int


class ImportInspectResponse(BaseModel):
    file_name: str
    sheets: list[ImportInspectSheet]


class ImportTemplatePreset(BaseModel):
    id: str
    label: str
    description: str
    options: dict[str, object]


class ImportMappingProposalResponse(BaseModel):
    session_id: str
    file_name: str
    owner_user_id: str
    total_rows: int
    columns: list[str]
    mapping_suggestions: list[MappingProposal]
    guessed_by_model: str
    warning: str | None = None
    parse_options: dict[str, object] | None = None


class SheetMappingProposalItem(BaseModel):
    sheet_name: str
    proposal: ImportMappingProposalResponse


class ImportMappingProposalBatchResponse(BaseModel):
    file_name: str
    owner_user_id: str
    sheets: list[SheetMappingProposalItem]
    total_rows: int


class MappingConfirmationItem(BaseModel):
    source_column_name: str
    target_field_name: str | None = None
    confirmed_by_user: bool = True
    user_override: bool = False
    transform_hint: str | None = None


class SheetMappingOverride(BaseModel):
    sheet_name: str
    mapping: list[MappingConfirmationItem]


# Request models intentionally have no owner_user_id / organization_id: tenant scope comes from
# the authenticated membership. Extra client-sent keys are ignored by pydantic.
class ImportMappingConfirmationRequest(BaseModel):
    session_id: str
    mapping: list[MappingConfirmationItem]
    sheet_overrides: list[SheetMappingOverride] = []


class SheetImportMappingConfirmationRequest(BaseModel):
    sheet_name: str
    session_id: str
    mapping: list[MappingConfirmationItem]
    sheet_overrides: list[SheetMappingOverride] = []


class ImportMappingConfirmationBatchRequest(BaseModel):
    sheets: list[SheetImportMappingConfirmationRequest]


class ImportExecuteResponse(BaseModel):
    session_id: str
    status: str
    total_rows: int
    valid_rows: int
    invalid_rows: int
    imported_rows: int
    # Valid rows skipped because they matched several existing contracts (counted in invalid_rows).
    ambiguous_rows: int = 0
    errors_preview: list[dict]
    service_summary: "ServiceSummary | None" = None


class ServiceIssue(BaseModel):
    sheet: str
    row: int | None
    reason: str


class ServiceSummary(BaseModel):
    matched: int = 0
    unmatched: int = 0
    ambiguous: int = 0
    invalid: int = 0
    conflicts: int = 0
    issues: list[ServiceIssue] = Field(default_factory=list)


class SheetImportExecuteItem(BaseModel):
    sheet_name: str
    result: ImportExecuteResponse


class ImportExecuteBatchResponse(BaseModel):
    owner_user_id: str
    total_rows: int
    valid_rows: int
    invalid_rows: int
    imported_rows: int
    ambiguous_rows: int = 0
    sheets: list[SheetImportExecuteItem]
    errors_preview: list[dict]
    service_summary: ServiceSummary | None = None


class ContractsListItem(BaseModel):
    currency: str = "PLN"
    id: str
    contract_number: str | None
    billboard_code: str | None = None
    asset_name: str | None = None
    billboard_type: str | None = None
    advertiser_name: str
    property_owner_name: str | None = None
    city: str | None
    location_address: str | None = None
    investment_name: str | None = None
    gps_coordinates_raw: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    surface_size: str | None = None
    service_provider: str | None = None
    service_date_text: str | None = None
    start_date: str | None = None
    expiry_date: str
    expiry_unknown: bool = False
    contract_status: str
    monthly_rent_net: float | None
    total_contract_value_net: float | None = None
    contact_person: str | None = None
    contact_phone: str | None = None
    contact_email: str | None = None
    notes: str | None = None
    photo_url: str | None = None
    location_assessment: LocationAssessmentSummary


class ContractCustomColumnItem(BaseModel):
    # Routes return ORM rows (ContractCustomColumn) directly.
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    prompt_template: str
    output_type: str
    is_active: bool


class ContractCustomValueItem(BaseModel):
    status: str
    value_text: str | None = None
    value_number: float | None = None
    error_message: str | None = None
    computed_at: str | None = None


class ContractsListItemWithCustom(ContractsListItem):
    custom_values: dict[str, ContractCustomValueItem] = {}


class ContractsListResponse(BaseModel):
    items: list[ContractsListItemWithCustom]
    custom_columns: list[ContractCustomColumnItem] = []


class ContractCustomColumnCreateRequest(BaseModel):
    name: str
    prompt_template: str
    output_type: str = "text"


class ContractCustomColumnCreateResponse(BaseModel):
    column: ContractCustomColumnItem


class ContractCustomColumnsListResponse(BaseModel):
    items: list[ContractCustomColumnItem]

