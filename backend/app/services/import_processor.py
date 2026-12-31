from __future__ import annotations

import logging
import json
import math
import re
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse
from urllib.request import urlopen

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import PLACEHOLDER_CONTRACT_EXPIRY
from app.core.config import get_settings
from app.models.models import BillboardType, Contract, ImportColumnMapping, ImportRow, ImportRowStatus, ImportSession, ImportStatus
from app.schemas.imports import ImportExecuteResponse, ImportMappingConfirmationRequest, ServiceSummary
from app.services.custom_columns import compute_active_columns_for_contracts
from app.services.import_excel import is_noise_import_row, is_probable_summary_raw_row
from app.services.import_guesser import parse_date, parse_decimal
from app.services.geocoding import prepare_location_change
from app.services.llm_gateway import chat_json_with_fallback
from app.services.import_service_sheet import (
    apply_service_sheets, classify_service_origins, combine_service_summaries, is_service_row,
)

MISSING_ADVERTISER_PLACEHOLDER = "DO_UZUPELNIENIA"
LP_COLUMN_TOKENS = frozenset({"l.p", "lp", "l_p", "l p"})
_MAPS_APP_HOSTS = {"maps.app.goo.gl", "www.maps.app.goo.gl"}
_CONTACT_PERSON_MAX_LEN = 255
_CONTACT_PHONE_MAX_LEN = 64
_CONTACT_EMAIL_MAX_LEN = 255
_ASSET_NAME_MAX_LEN = 255
_GOOGLE_COORD_PATTERNS = (
    re.compile(r"@(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)"),
    re.compile(r"[?&]q=(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)"),
    re.compile(r"[?&]query=(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)"),
)
_GPS_COORD_PAIR_PATTERN = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")
logger = logging.getLogger("uvicorn.error")


def normalize_value(target_field_name: str, value: Any) -> Any:
    date_fields = {"start_date", "expiry_date"}
    decimal_fields = {
        "latitude",
        "longitude",
        "monthly_rent_net",
        "monthly_rent_gross",
        "total_contract_value_net",
        "vat_rate",
    }
    text_fields = {
        "contract_number",
        "advertiser_name",
        "investment_name",
        "property_owner_name",
        "billboard_code",
        "billboard_type",
        "asset_name",
        "surface_size",
        "location_address",
        "city",
        "currency",
        "contact_person",
        "contact_phone",
        "contact_email",
        "notes",
        "gps_coordinates",
    }

    if target_field_name in date_fields:
        return parse_date(value)
    if target_field_name in decimal_fields:
        return parse_decimal(value)
    if target_field_name in text_fields:
        if value is None:
            return None
        if isinstance(value, float):
            if value != value:
                return None
            if value.is_integer():
                as_str = str(int(value))
            else:
                as_str = str(value)
            stripped = as_str.strip()
            return stripped or None
        as_str = str(value).strip()
        return as_str or None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return value


def _is_valid_coord_pair(latitude: float, longitude: float) -> bool:
    return -90.0 <= latitude <= 90.0 and -180.0 <= longitude <= 180.0


def _extract_google_coords_from_url(url: str) -> tuple[float, float] | None:
    for pattern in _GOOGLE_COORD_PATTERNS:
        match = pattern.search(url)
        if not match:
            continue
        latitude = float(match.group(1))
        longitude = float(match.group(2))
        if _is_valid_coord_pair(latitude, longitude):
            return latitude, longitude
    return None


def _parse_gps_coordinate_pair(raw_value: str) -> tuple[float, float] | None:
    match = _GPS_COORD_PAIR_PATTERN.match(raw_value.strip())
    if not match:
        return None
    latitude = float(match.group(1))
    longitude = float(match.group(2))
    if _is_valid_coord_pair(latitude, longitude):
        return latitude, longitude
    return None


def _is_maps_app_shortlink(gps_link: str) -> bool:
    parsed = urlparse(gps_link.strip())
    if parsed.scheme not in {"http", "https"}:
        return False
    return parsed.netloc.lower() in _MAPS_APP_HOSTS


def _resolve_maps_app_shortlink(gps_link: str) -> tuple[float, float] | None:
    settings = get_settings()
    if not _is_maps_app_shortlink(gps_link):
        return None
    try:
        with urlopen(gps_link, timeout=settings.maps_link_resolve_timeout_seconds) as resp:  # noqa: S310
            final_url = resp.geturl()
    except Exception:  # noqa: BLE001
        return None
    return _extract_google_coords_from_url(final_url)


def _resolve_gps_payload(gps_link: str | None) -> tuple[Decimal, Decimal] | None:
    if not gps_link:
        return None
    resolved = _resolve_maps_app_shortlink(gps_link)
    if resolved is None:
        return None
    return Decimal(str(resolved[0])), Decimal(str(resolved[1]))


def _to_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return parse_date(value)


def _to_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except Exception:  # noqa: BLE001
        return None


def _clean_party_field(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, float) and value != value:
        return None
    if isinstance(value, str):
        s = value.strip()
        if not s or s in {"?", "-", "—", "..", "…"}:
            return None
        return s
    return value


def _to_limited_text(value: Any, max_len: int) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    return s[:max_len]


def _is_lp_like_column(source_column_name: str) -> bool:
    normalized = (
        source_column_name.strip().lower().replace(".", "").replace("_", " ").replace("-", " ")
    )
    compact = normalized.replace(" ", "")
    return normalized in LP_COLUMN_TOKENS or compact in LP_COLUMN_TOKENS


def _sanitize_mapping_dict(mapping: dict[str, str]) -> dict[str, str]:
    sanitized: dict[str, str] = {}
    for source_column_name, target_field_name in mapping.items():
        if target_field_name == "contract_number" and _is_lp_like_column(source_column_name):
            continue
        sanitized[source_column_name] = target_field_name
    return sanitized


def _coerce_billboard_type(raw: Any) -> BillboardType:
    if raw is None or raw == "":
        return BillboardType.other
    if isinstance(raw, BillboardType):
        return raw
    s = str(raw).strip().lower().replace(" ", "_").replace("-", "_")
    aliases = {
        "led": BillboardType.led,
        "citylight": BillboardType.citylight,
        "city_light": BillboardType.citylight,
        "backlight": BillboardType.backlight,
        "backlit": BillboardType.backlight,
        "classic": BillboardType.classic,
        "inny": BillboardType.other,
        "other": BillboardType.other,
    }
    if s in aliases:
        return aliases[s]
    try:
        return BillboardType(s)
    except ValueError:
        return BillboardType.other


def _to_json_safe(value: Any) -> Any:
    def _sanitize_json_value(raw: Any) -> Any:
        if isinstance(raw, float):
            if math.isnan(raw) or math.isinf(raw):
                return None
            return raw
        if isinstance(raw, dict):
            return {str(key): _sanitize_json_value(val) for key, val in raw.items()}
        if isinstance(raw, (list, tuple, set)):
            return [_sanitize_json_value(item) for item in raw]
        return raw

    sanitized = _sanitize_json_value(value)
    return json.loads(json.dumps(sanitized, default=str, allow_nan=False))


def _raw_row_excerpt(raw_row: dict[str, Any], max_items: int = 4) -> dict[str, Any]:
    excerpt: dict[str, Any] = {}
    for key, value in raw_row.items():
        if value is None:
            continue
        s = str(value).strip()
        if not s:
            continue
        excerpt[str(key)] = s
        if len(excerpt) >= max_items:
            break
    return excerpt


def _norm_key(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s.lower() if s else None


def _normalize_text_for_key(value: Any) -> str | None:
    raw = _norm_key(value)
    if not raw:
        return None
    normalized = re.sub(r"\s+", " ", raw).strip()
    return normalized or None


def _normalize_address_for_key(value: Any) -> str | None:
    normalized = _normalize_text_for_key(value)
    if not normalized:
        return None
    normalized = re.sub(r"[,.]+", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized or None


def _dedupe_key(normalized_payload: dict[str, Any]) -> tuple[str, str] | None:
    contract_number = _norm_key(normalized_payload.get("contract_number"))
    if contract_number:
        return ("contract_number", contract_number)
    billboard_code = _norm_key(normalized_payload.get("billboard_code"))
    if billboard_code:
        return ("billboard_code", billboard_code)
    asset_name = _normalize_text_for_key(normalized_payload.get("asset_name"))
    city = _normalize_text_for_key(normalized_payload.get("city"))
    address = _normalize_address_for_key(normalized_payload.get("location_address"))
    if asset_name and city and address:
        return ("asset_location_v1", f"{asset_name}|{city}|{address}")
    advertiser = _norm_key(normalized_payload.get("advertiser_name"))
    city = _norm_key(normalized_payload.get("city"))
    address = _norm_key(normalized_payload.get("location_address"))
    expiry = _norm_key(normalized_payload.get("expiry_date"))
    if advertiser and city and address and expiry:
        return ("composite_v1", f"{advertiser}|{city}|{address}|{expiry}")
    return None


def _all_match_keys(normalized_payload: dict[str, Any]) -> list[tuple[str, str]]:
    keys: list[tuple[str, str]] = []
    primary = _dedupe_key(normalized_payload)
    if primary:
        keys.append(primary)
    contract_number = _normalize_text_for_key(normalized_payload.get("contract_number"))
    if contract_number and ("contract_number", contract_number) not in keys:
        keys.append(("contract_number", contract_number))
    billboard_code = _normalize_text_for_key(normalized_payload.get("billboard_code"))
    if billboard_code and ("billboard_code", billboard_code) not in keys:
        keys.append(("billboard_code", billboard_code))
    asset_name = _normalize_text_for_key(normalized_payload.get("asset_name"))
    city = _normalize_text_for_key(normalized_payload.get("city"))
    address = _normalize_address_for_key(normalized_payload.get("location_address"))
    if asset_name and city and address:
        asset_location = ("asset_location_v1", f"{asset_name}|{city}|{address}")
        if asset_location not in keys:
            keys.append(asset_location)
    advertiser = _normalize_text_for_key(normalized_payload.get("advertiser_name"))
    expiry = _normalize_text_for_key(normalized_payload.get("expiry_date"))
    if advertiser and city and address and expiry:
        composite = ("composite_v1", f"{advertiser}|{city}|{address}|{expiry}")
        if composite not in keys:
            keys.append(composite)
    return keys


def _contract_match_keys(contract: Contract) -> list[tuple[str, str]]:
    payload = {
        "contract_number": contract.contract_number,
        "billboard_code": contract.billboard_code,
        "asset_name": contract.asset_name,
        "city": contract.city,
        "location_address": contract.location_address,
        "advertiser_name": contract.advertiser_name,
        "expiry_date": contract.expiry_date.isoformat() if contract.expiry_date else None,
    }
    keys = _all_match_keys(payload)
    source_file_name = (contract.source_file_name or "").strip()
    if source_file_name and contract.source_row_number is not None:
        keys.insert(0, ("source_file_row", f"{source_file_name}|{contract.source_row_number}"))
    return keys


def _register_contract_match_keys(
    existing_by_key: dict[tuple[str, str], list[Contract]],
    contract: Contract,
) -> None:
    for match_key in _contract_match_keys(contract):
        bucket = existing_by_key.setdefault(match_key, [])
        if any(item.id == contract.id for item in bucket):
            continue
        bucket.append(contract)


class AmbiguousContractMatch(Exception):
    """More than one existing organization contract matches an import row and nothing breaks the tie."""

    def __init__(self, match_key: tuple[str, str], candidate_count: int) -> None:
        super().__init__(f"{match_key[0]}={match_key[1]} matches {candidate_count} contracts")
        self.match_key = match_key
        self.candidate_count = candidate_count


def _pick_matching_existing_contract(
    *,
    existing_by_key: dict[tuple[str, str], list[Contract]],
    row_match_keys: list[tuple[str, str]],
    used_existing_contract_ids: set[str],
    source_file_name: str | None = None,
    source_row_number: int | None = None,
) -> Contract | None:
    """Return the single existing contract matching the row, or None to create a new one.

    Keys are tried in priority order. A key with exactly one unused candidate wins. With several
    candidates, the contract last imported from the same file + row breaks the tie (re-import of
    the same file); otherwise AmbiguousContractMatch is raised so the caller skips the row instead
    of silently overwriting an arbitrary (possibly a colleague's) contract.
    """
    file_name = (source_file_name or "").strip()
    for match_key in row_match_keys:
        candidates = [
            candidate
            for candidate in existing_by_key.get(match_key, [])
            if candidate.id not in used_existing_contract_ids
        ]
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            same_row = [
                candidate
                for candidate in candidates
                if file_name
                and (candidate.source_file_name or "").strip() == file_name
                and candidate.source_row_number == source_row_number
            ]
            if len(same_row) == 1:
                return same_row[0]
            raise AmbiguousContractMatch(match_key, len(candidates))
    return None


def _is_empty_import_value(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _merge_into_existing_contract(
    contract: Contract,
    normalized_payload: dict[str, Any],
    *,
    advertiser_fallback_applied: bool,
) -> None:
    """Merge a re-imported row into an existing contract without erasing data.

    Empty cells (None / blank) never overwrite existing values, and auto-filled placeholders
    (missing advertiser, placeholder expiry, default type/currency) never replace real values.
    """
    values: dict[str, Any] = {
        "contract_number": normalized_payload.get("contract_number"),
        "investment_name": normalized_payload.get("investment_name"),
        "property_owner_name": normalized_payload.get("property_owner_name"),
        "billboard_code": normalized_payload.get("billboard_code"),
        "asset_name": _to_limited_text(normalized_payload.get("asset_name"), _ASSET_NAME_MAX_LEN),
        "surface_size": normalized_payload.get("surface_size"),
        "location_address": normalized_payload.get("location_address"),
        "city": normalized_payload.get("city"),
        "latitude": _to_decimal(normalized_payload.get("latitude")),
        "longitude": _to_decimal(normalized_payload.get("longitude")),
        "start_date": normalized_payload.get("start_date"),
        "monthly_rent_net": _to_decimal(normalized_payload.get("monthly_rent_net")),
        "monthly_rent_gross": _to_decimal(normalized_payload.get("monthly_rent_gross")),
        "total_contract_value_net": _to_decimal(normalized_payload.get("total_contract_value_net")),
        "currency": normalized_payload.get("currency"),
        "vat_rate": _to_decimal(normalized_payload.get("vat_rate")),
        "contact_person": _to_limited_text(normalized_payload.get("contact_person"), _CONTACT_PERSON_MAX_LEN),
        "contact_phone": _to_limited_text(normalized_payload.get("contact_phone"), _CONTACT_PHONE_MAX_LEN),
        "contact_email": _to_limited_text(normalized_payload.get("contact_email"), _CONTACT_EMAIL_MAX_LEN),
        "notes": normalized_payload.get("notes"),
        "gps_coordinates_raw": normalized_payload.get("gps_coordinates"),
    }
    if not advertiser_fallback_applied:
        values["advertiser_name"] = normalized_payload.get("advertiser_name")
    expiry = _to_date(normalized_payload.get("expiry_date"))
    if expiry is not None and expiry != PLACEHOLDER_CONTRACT_EXPIRY:
        values["expiry_date"] = expiry
    if not _is_empty_import_value(normalized_payload.get("billboard_type")):
        values["billboard_type"] = _coerce_billboard_type(normalized_payload.get("billboard_type"))
    discard = prepare_location_change(contract, {
        attr: value for attr, value in values.items() if not _is_empty_import_value(value)
    })
    for attr in discard:
        values.pop(attr, None)
    for attr, value in values.items():
        if not _is_empty_import_value(value):
            setattr(contract, attr, value)


def _attempt_llm_row_repair(
    *,
    raw_row: dict[str, Any],
    normalized_payload: dict[str, Any],
) -> dict[str, Any] | None:
    settings = get_settings()
    if not settings.import_llm_row_repair:
        return None
    system_prompt = (
        "You repair a single import row. Return strict JSON with object key 'patch'. "
        "Allowed patch keys: advertiser_name, expiry_date. "
        "Use null when unsure and never return extra keys."
    )
    user_prompt = json.dumps(
        {
            "raw_row": raw_row,
            "normalized_payload": normalized_payload,
            "required_fields": ["advertiser_name", "expiry_date"],
            "output_schema": {"patch": {"advertiser_name": "string|null", "expiry_date": "string|null"}},
        },
        ensure_ascii=False,
    )
    try:
        payload, _ = chat_json_with_fallback(
            use_case="import",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=0.0,
        )
    except Exception:  # noqa: BLE001
        return None
    patch = payload.get("patch")
    if not isinstance(patch, dict):
        return None
    repaired: dict[str, Any] = {}
    if "advertiser_name" in patch:
        repaired["advertiser_name"] = _clean_party_field(patch.get("advertiser_name"))
    if "expiry_date" in patch:
        repaired["expiry_date"] = parse_date(patch.get("expiry_date"))
    return repaired


async def confirm_mapping_and_import(
    db: AsyncSession,
    payload: ImportMappingConfirmationRequest,
    *,
    user_id: str,
    organization_id: str,
    commit: bool = True,
    defer_services: bool = False,
) -> ImportExecuteResponse:
    """Merge-only import into the organization's shared portfolio.

    Rows update their unique matching contract or create a new one; contracts absent from the
    file are never deleted (a "replace" mode would need an admin-only dry-run preview first).
    """
    session = await db.get(ImportSession, payload.session_id)
    if session is None or session.organization_id != organization_id:
        raise ValueError("Import session not found.")

    try:
        storage_payload = json.loads(session.storage_path or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError("Stored import session payload is invalid JSON.") from exc
    source_rows = storage_payload.get("all_rows")
    if not isinstance(source_rows, list):
        raise ValueError("Import session has no parsed source rows. Re-upload the file and try again.")
    # Older sessions may have put service rows into the rental payload. Do not delete
    # their provenance or try to reconstruct physical row numbers; require a fresh upload.
    if any(
        isinstance(row, dict) and is_service_row(row)
        for row in source_rows
    ):
        raise ValueError("Legacy service session must be re-uploaded.")

    existing_mappings = (
        await db.execute(
            select(ImportColumnMapping).where(
                ImportColumnMapping.import_session_id == payload.session_id,
                ImportColumnMapping.organization_id == organization_id,
            )
        )
    ).scalars().all()
    by_source = {m.source_column_name: m for m in existing_mappings}

    for proposed in payload.mapping:
        mapped = by_source.get(proposed.source_column_name)
        if not mapped:
            continue
        mapped.target_field_name = proposed.target_field_name
        mapped.confirmed_by_user = proposed.confirmed_by_user
        mapped.user_override = proposed.user_override
        mapped.transform_hint = proposed.transform_hint

    session.status = ImportStatus.confirmed

    linked_source_rows = (
        await db.execute(
            select(ImportRow.source_row_number, ImportRow.raw_payload, ImportRow.contract_id)
            .join(ImportSession, ImportSession.id == ImportRow.import_session_id)
            .where(
                ImportSession.organization_id == organization_id,
                ImportSession.original_file_name == session.original_file_name,
                ImportRow.organization_id == organization_id,
                ImportRow.contract_id.is_not(None),
            )
        )
    ).all()
    await db.execute(delete(ImportRow).where(ImportRow.import_session_id == payload.session_id))

    mapped_columns = _sanitize_mapping_dict(
        {
            item.source_column_name: item.target_field_name
            for item in payload.mapping
            if item.target_field_name and item.confirmed_by_user
        }
    )
    transform_hints = {item.source_column_name: item.transform_hint for item in payload.mapping if item.transform_hint}
    sheet_mapped_columns: dict[str, dict[str, str]] = {}
    sheet_transform_hints: dict[str, dict[str, str]] = {}
    for override in payload.sheet_overrides:
        normalized_name = override.sheet_name.strip()
        if not normalized_name:
            continue
        sheet_mapped_columns[normalized_name] = _sanitize_mapping_dict(
            {
                item.source_column_name: item.target_field_name
                for item in override.mapping
                if item.target_field_name and item.confirmed_by_user
            }
        )
        sheet_transform_hints[normalized_name] = {
            item.source_column_name: item.transform_hint for item in override.mapping if item.transform_hint
        }

    contracts_to_create: list[Contract] = []
    contracts_to_update: list[Contract] = []
    row_links: list[tuple[ImportRow, Contract]] = []
    invalid_preview: list[dict[str, Any]] = []
    valid_rows = 0
    invalid_rows = 0
    llm_repairs_used = 0
    llm_repair_limit = 25
    dedupe_key_counts: Counter[tuple[str, str]] = Counter()
    validation_reason_counts: Counter[str] = Counter()
    rows_without_dedupe_key = 0
    rows_matched_existing = 0
    rows_created_new = 0
    ambiguous_rows = 0
    gps_values_total = 0
    gps_pair_resolved = 0
    gps_invalid_format = 0
    if db.bind.dialect.name == "sqlite":
        await db.execute(text("UPDATE contracts SET id = id WHERE 0"))
    existing_contracts = (
        await db.execute(
            select(Contract).where(Contract.organization_id == organization_id)
            .order_by(Contract.id).with_for_update()
        )
    ).scalars().all()
    existing_by_key: dict[tuple[str, str], list[Contract]] = {}
    existing_by_id = {contract.id: contract for contract in existing_contracts}
    linked_by_source: dict[tuple[int, str], set[str]] = {}
    for row_number, raw_payload, contract_id in linked_source_rows:
        if contract_id is not None and isinstance(raw_payload, dict):
            source_key = (row_number, json.dumps(raw_payload, ensure_ascii=False, sort_keys=True))
            linked_by_source.setdefault(source_key, set()).add(contract_id)
    used_existing_contract_ids: set[str] = set()
    service_ids, _ = await classify_service_origins(db, organization_id, existing_contracts)
    for contract in existing_contracts:
        if contract.id in service_ids:
            continue
        _register_contract_match_keys(existing_by_key, contract)

    mapped_target_fields = sorted(set(mapped_columns.values()))
    logger.info(
        "import_confirm_start session_id=%s source_rows=%d mapped_columns=%d mapped_targets=%s sheet_overrides=%d existing_contracts=%d",
        session.id,
        len(source_rows),
        len(mapped_columns),
        ",".join(mapped_target_fields) if mapped_target_fields else "-",
        len(sheet_mapped_columns),
        len(existing_contracts),
    )

    for row_index, raw_row in enumerate(source_rows, start=1):
        if not isinstance(raw_row, dict):
            invalid_rows += 1
            validation_reason_counts["row:Invalid row payload"] += 1
            if len(invalid_preview) < 10:
                invalid_preview.append({"row": row_index, "errors": [{"field": "row", "reason": "Invalid row payload"}]})
            continue
        normalized_payload: dict[str, Any] = {}
        validation_errors: list[dict[str, str]] = []
        row_source_sheet = str(raw_row.get("__source_sheet") or "").strip()
        row_mapping = dict(mapped_columns)
        row_transform_hints = dict(transform_hints)
        if row_source_sheet and row_source_sheet in sheet_mapped_columns:
            row_mapping.update(sheet_mapped_columns[row_source_sheet])
            row_transform_hints.update(sheet_transform_hints.get(row_source_sheet, {}))

        for source_column, target_field in row_mapping.items():
            raw_value = raw_row.get(source_column)
            normalized_value = normalize_value(target_field, raw_value)
            if target_field in {"start_date", "expiry_date"} and row_transform_hints.get(source_column):
                normalized_value = parse_date(raw_value)
            normalized_payload[target_field] = normalized_value

        normalized_payload["advertiser_name"] = _clean_party_field(normalized_payload.get("advertiser_name"))
        normalized_payload["property_owner_name"] = _clean_party_field(normalized_payload.get("property_owner_name"))
        advertiser_fallback_applied = False

        if not normalized_payload.get("advertiser_name") and normalized_payload.get("property_owner_name"):
            normalized_payload["advertiser_name"] = normalized_payload["property_owner_name"]
            advertiser_fallback_applied = True
        if not normalized_payload.get("advertiser_name"):
            normalized_payload["advertiser_name"] = MISSING_ADVERTISER_PLACEHOLDER
            advertiser_fallback_applied = True

        if not normalized_payload.get("expiry_date"):
            normalized_payload["expiry_date"] = PLACEHOLDER_CONTRACT_EXPIRY

        gps_link = normalized_payload.get("gps_coordinates")
        if gps_link:
            gps_values_total += 1
            gps_link_str = str(gps_link).strip()
            normalized_payload["gps_coordinates"] = gps_link_str
            coords = _parse_gps_coordinate_pair(gps_link_str)
            if coords is None:
                gps_invalid_format += 1
            else:
                gps_pair_resolved += 1
                normalized_payload["latitude"] = Decimal(str(coords[0]))
                normalized_payload["longitude"] = Decimal(str(coords[1]))

        if is_probable_summary_raw_row(raw_row):
            validation_errors.append(
                {"field": "row", "reason": "Wiersz pominięty (RAZEM/SUMA lub pusty)."}
            )
        if not normalized_payload.get("expiry_date"):
            validation_errors.append({"field": "expiry_date", "reason": "Required field missing or invalid date"})
        if is_noise_import_row(normalized_payload):
            validation_errors.append(
                {"field": "row", "reason": "Wiersz pominięty (suma częściowa, nagłówek grupy lub pusty klient)."}
            )

        needs_repair = any(err["field"] in {"advertiser_name", "expiry_date"} for err in validation_errors)
        if needs_repair and llm_repairs_used < llm_repair_limit:
            repaired = _attempt_llm_row_repair(raw_row=raw_row, normalized_payload=normalized_payload)
            if repaired:
                llm_repairs_used += 1
                if repaired.get("advertiser_name"):
                    normalized_payload["advertiser_name"] = repaired["advertiser_name"]
                if repaired.get("expiry_date"):
                    normalized_payload["expiry_date"] = repaired["expiry_date"]
                validation_errors = []
                if not normalized_payload.get("expiry_date"):
                    validation_errors.append({"field": "expiry_date", "reason": "Required field missing or invalid date"})
                if is_noise_import_row(normalized_payload):
                    validation_errors.append(
                        {"field": "row", "reason": "Wiersz pominięty (suma częściowa, nagłówek grupy lub pusty klient)."}
                    )

        existing_contract: Contract | None = None
        if not validation_errors:
            try:
                row_match_keys = _all_match_keys(normalized_payload)
                existing_contract = _pick_matching_existing_contract(
                    existing_by_key=existing_by_key,
                    row_match_keys=row_match_keys,
                    used_existing_contract_ids=used_existing_contract_ids,
                    source_file_name=session.original_file_name,
                    source_row_number=row_index,
                )
                if existing_contract is None and not row_match_keys:
                    source_key = (row_index, json.dumps(_to_json_safe(raw_row), ensure_ascii=False, sort_keys=True))
                    linked_ids = {
                        contract_id for contract_id in linked_by_source.get(source_key, set())
                        if contract_id in existing_by_id
                        and contract_id not in used_existing_contract_ids
                        and contract_id not in service_ids
                    }
                    if len(linked_ids) > 1:
                        raise AmbiguousContractMatch(("source_row", ""), len(linked_ids))
                    if linked_ids:
                        existing_contract = existing_by_id[next(iter(linked_ids))]
            except AmbiguousContractMatch as exc:
                ambiguous_rows += 1
                validation_errors.append(
                    {
                        "field": "row",
                        "reason": (
                            f"Wiersz pominięty: pasuje do {exc.candidate_count} istniejących umów "
                            f"({exc.match_key[0]}). Popraw dane, aby dopasowanie było jednoznaczne."
                        ),
                    }
                )

        row_status = ImportRowStatus.invalid if validation_errors else ImportRowStatus.valid
        import_row = ImportRow(
            import_session_id=session.id,
            owner_user_id=user_id,
            organization_id=organization_id,
            source_row_number=row_index,
            raw_payload=_to_json_safe(raw_row),
            normalized_payload=_to_json_safe(normalized_payload),
            validation_errors=_to_json_safe({"errors": validation_errors}) if validation_errors else None,
            status=row_status,
        )
        db.add(import_row)

        if validation_errors:
            invalid_rows += 1
            for err in validation_errors:
                field = str(err.get("field") or "unknown")
                reason = str(err.get("reason") or "unknown")
                validation_reason_counts[f"{field}:{reason}"] += 1
            if len(invalid_preview) < 10:
                invalid_preview.append(
                    {"row": row_index, "errors": validation_errors, "raw_excerpt": _raw_row_excerpt(raw_row)}
                )
            continue

        valid_rows += 1
        key = _dedupe_key(normalized_payload)
        if key:
            dedupe_key_counts[key] += 1
        else:
            rows_without_dedupe_key += 1

        if existing_contract is not None:
            row_links.append((import_row, existing_contract))
            rows_matched_existing += 1
            existing_contract.source_file_name = session.original_file_name
            existing_contract.source_row_number = row_index
            _merge_into_existing_contract(
                existing_contract,
                normalized_payload,
                advertiser_fallback_applied=advertiser_fallback_applied,
            )
            contracts_to_update.append(existing_contract)
            used_existing_contract_ids.add(existing_contract.id)
            _register_contract_match_keys(existing_by_key, existing_contract)
            if advertiser_fallback_applied and len(invalid_preview) < 10:
                invalid_preview.append(
                    {
                        "row": row_index,
                        "errors": [
                            {
                                "field": "advertiser_name",
                                "reason": "Missing mapping/value filled automatically.",
                            }
                        ],
                        "raw_excerpt": _raw_row_excerpt(raw_row),
                    }
                )
        else:
            rows_created_new += 1
            contract = Contract(
                owner_user_id=user_id,
                organization_id=organization_id,
                source_file_name=session.original_file_name,
                source_row_number=row_index,
                contract_number=normalized_payload.get("contract_number"),
                advertiser_name=normalized_payload.get("advertiser_name"),
                investment_name=normalized_payload.get("investment_name"),
                property_owner_name=normalized_payload.get("property_owner_name"),
                billboard_code=normalized_payload.get("billboard_code"),
                asset_name=_to_limited_text(
                    normalized_payload.get("asset_name"),
                    _ASSET_NAME_MAX_LEN,
                ),
                billboard_type=_coerce_billboard_type(normalized_payload.get("billboard_type")),
                surface_size=normalized_payload.get("surface_size"),
                location_address=normalized_payload.get("location_address"),
                city=normalized_payload.get("city"),
                latitude=_to_decimal(normalized_payload.get("latitude")),
                longitude=_to_decimal(normalized_payload.get("longitude")),
                start_date=normalized_payload.get("start_date"),
                expiry_date=_to_date(normalized_payload.get("expiry_date")),
                monthly_rent_net=_to_decimal(normalized_payload.get("monthly_rent_net")),
                monthly_rent_gross=_to_decimal(normalized_payload.get("monthly_rent_gross")),
                total_contract_value_net=_to_decimal(normalized_payload.get("total_contract_value_net")),
                currency=normalized_payload.get("currency") or "PLN",
                vat_rate=_to_decimal(normalized_payload.get("vat_rate")),
                contact_person=_to_limited_text(
                    normalized_payload.get("contact_person"),
                    _CONTACT_PERSON_MAX_LEN,
                ),
                contact_phone=_to_limited_text(
                    normalized_payload.get("contact_phone"),
                    _CONTACT_PHONE_MAX_LEN,
                ),
                contact_email=_to_limited_text(
                    normalized_payload.get("contact_email"),
                    _CONTACT_EMAIL_MAX_LEN,
                ),
                notes=normalized_payload.get("notes"),
                gps_coordinates_raw=normalized_payload.get("gps_coordinates"),
            )
            contracts_to_create.append(contract)
            row_links.append((import_row, contract))
            if advertiser_fallback_applied and len(invalid_preview) < 10:
                invalid_preview.append(
                    {
                        "row": row_index,
                        "errors": [
                            {
                                "field": "advertiser_name",
                                "reason": "Missing mapping/value filled automatically.",
                            }
                        ],
                        "raw_excerpt": _raw_row_excerpt(raw_row),
                    }
                )

    for contract in contracts_to_create:
        db.add(contract)

    session.total_rows = len(source_rows)
    session.valid_rows = valid_rows
    session.invalid_rows = invalid_rows
    session.imported_rows = len(contracts_to_create) + len(contracts_to_update)
    session.status = ImportStatus.failed if session.imported_rows == 0 else ImportStatus.completed
    session.completed_at = datetime.utcnow()

    dedupe_collision_summary: dict[str, dict[str, int]] = {}
    dedupe_types = sorted({dedupe_key[0] for dedupe_key in dedupe_key_counts})
    for dedupe_type in dedupe_types:
        group_sizes = [count for (key_type, _), count in dedupe_key_counts.items() if key_type == dedupe_type]
        repeated_groups = [count for count in group_sizes if count > 1]
        dedupe_collision_summary[dedupe_type] = {
            "unique_keys": len(group_sizes),
            "repeated_keys": len(repeated_groups),
            "rows_in_repeated_keys": int(sum(repeated_groups)),
            "max_group_size": int(max(repeated_groups) if repeated_groups else 0),
        }
    logger.info(
        "import_confirm_summary session_id=%s total_rows=%d valid_rows=%d invalid_rows=%d imported_rows=%d created=%d updated=%d ambiguous=%d rows_without_dupe_key=%d llm_repairs_used=%d gps_values_total=%d gps_pair_resolved=%d gps_invalid_format=%d validation_top=%s dedupe_collisions=%s",
        session.id,
        session.total_rows,
        session.valid_rows,
        session.invalid_rows,
        session.imported_rows,
        rows_created_new,
        rows_matched_existing,
        ambiguous_rows,
        rows_without_dedupe_key,
        llm_repairs_used,
        gps_values_total,
        gps_pair_resolved,
        gps_invalid_format,
        dict(validation_reason_counts.most_common(8)),
        dedupe_collision_summary,
    )

    await db.flush()
    for import_row, contract in row_links:
        import_row.contract_id = contract.id
    if contracts_to_create:
        await compute_active_columns_for_contracts(
            db=db,
            user_id=user_id,
            organization_id=organization_id,
            contracts=contracts_to_create,
        )

    result = ImportExecuteResponse(
        session_id=session.id,
        status=session.status.value,
        total_rows=session.total_rows,
        valid_rows=session.valid_rows,
        invalid_rows=session.invalid_rows,
        imported_rows=session.imported_rows,
        ambiguous_rows=ambiguous_rows,
        errors_preview=invalid_preview,
    )
    if not defer_services:
        await finish_service_import(db, session, storage_payload, result, organization_id)
    if commit:
        await db.commit()
    return result


async def finish_service_import(
    db: AsyncSession,
    session: ImportSession,
    storage_payload: dict[str, Any],
    result: ImportExecuteResponse,
    organization_id: str,
    summary: ServiceSummary | None = None,
) -> None:
    sheets = storage_payload.get("service_sheets") or []
    if not sheets:
        return
    if summary is None:
        await db.flush()
        summary = combine_service_summaries(await apply_service_sheets(db, organization_id, sheets))
    failures = summary.unmatched + summary.ambiguous + summary.invalid + summary.conflicts
    service_rows = summary.matched + failures
    result.service_summary = summary
    result.total_rows += service_rows
    result.valid_rows += summary.matched
    result.invalid_rows += failures
    result.imported_rows += summary.matched
    result.status = "completed" if result.imported_rows else "failed"
    session.total_rows = result.total_rows
    session.valid_rows = result.valid_rows
    session.invalid_rows = result.invalid_rows
    session.imported_rows = result.imported_rows
    session.status = ImportStatus(result.status)
