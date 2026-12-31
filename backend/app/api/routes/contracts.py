from datetime import date, datetime, UTC
from decimal import Decimal
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.exceptions import HTTPException as StarletteHTTPException
from supabase import create_client

from app.constants import PLACEHOLDER_CONTRACT_EXPIRY
from app.core.config import get_settings
from app.core.database import get_db
from app.core.membership import MembershipContext, get_current_membership, require_admin, require_writer
from app.models.models import (
    Contract,
    ContractCustomColumn,
    ContractCustomValue,
    ContractLocationAssessment,
    ContractStatus,
)
from app.schemas.contracts_write import ContractCreateBody, ContractUpdateBody
from app.schemas.geocoding import GeocodeConfirmation, GeocodeConsent
from app.schemas.imports import ContractCustomColumnItem, ContractCustomValueItem, ContractsListResponse
from app.schemas.location_assessment import (
    LocationAssessmentConsent,
    LocationAssessmentResponse,
    LocationAssessmentSummary,
)
from app.services.import_processor import _coerce_billboard_type
from app.services.geocoding import has_coordinates, prepare_location_change, search
from app.services.location_assessment import assessment_response, generate_assessment, get_assessment

router = APIRouter(prefix="/contracts", tags=["contracts"])


class _GeocodingRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def localized_handler(request):
            try:
                return await handler(request)
            except RequestValidationError:
                detail = (
                    "Aby wyszukać adres, wyraź zgodę na jego wysłanie."
                    if self.name == "geocode_contract"
                    else "Podaj miasto, adres i prawidłowe współrzędne."
                )
                return JSONResponse(status_code=422, content={"detail": detail})
            except StarletteHTTPException as exc:
                if exc.status_code == 401:
                    detail = "Zaloguj się ponownie, aby kontynuować."
                elif exc.status_code == 403:
                    code = str(exc.detail).split(":", 1)[0]
                    messages = {
                        "read_only": "Masz dostęp tylko do odczytu.",
                        "not_a_member": "Twoje konto nie należy do żadnej organizacji.",
                        "insufficient_role": "Nie masz uprawnień do tej operacji.",
                    }
                    detail = f"{code}: {messages[code]}" if code in messages else "Nie masz uprawnień do tej operacji."
                elif exc.status_code == 404:
                    detail = "Nie znaleziono umowy."
                else:
                    raise
                raise HTTPException(exc.status_code, detail=detail, headers=exc.headers) from None

        return localized_handler


geocoding_router = APIRouter(route_class=_GeocodingRoute)


def _decimal_to_float(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(value)


def _contract_to_dict(
    contract: Contract,
    *,
    photo_url_override: str | None = None,
) -> dict[str, object | None]:
    return {
        "id": contract.id,
        "contract_number": contract.contract_number,
        "billboard_code": contract.billboard_code,
        "asset_name": contract.asset_name,
        "billboard_type": contract.billboard_type.value if contract.billboard_type else None,
        "advertiser_name": contract.advertiser_name,
        "investment_name": contract.investment_name,
        "property_owner_name": contract.property_owner_name,
        "city": contract.city,
        "location_address": contract.location_address,
        "latitude": float(contract.latitude) if contract.latitude is not None else None,
        "longitude": float(contract.longitude) if contract.longitude is not None else None,
        "gps_coordinates_raw": contract.gps_coordinates_raw,
        "surface_size": contract.surface_size,
        "service_provider": contract.service_provider,
        "service_date_text": contract.service_date_text,
        "start_date": contract.start_date.isoformat() if contract.start_date else None,
        "expiry_date": contract.expiry_date.isoformat(),
        "expiry_unknown": contract.expiry_date == PLACEHOLDER_CONTRACT_EXPIRY,
        "contract_status": contract.contract_status.value,
        "monthly_rent_net": _decimal_to_float(contract.monthly_rent_net),
        "currency": contract.currency,
        "total_contract_value_net": _decimal_to_float(contract.total_contract_value_net),
        "contact_person": contract.contact_person,
        "contact_phone": contract.contact_phone,
        "contact_email": contract.contact_email,
        "notes": contract.notes,
        "photo_url": photo_url_override if photo_url_override is not None else contract.photo_url,
    }


def _location_assessment_summary(
    contract: Contract,
    record: ContractLocationAssessment | None,
) -> LocationAssessmentSummary:
    assessment = assessment_response(contract, record)
    return LocationAssessmentSummary(
        status=assessment.status,
        stale=assessment.stale,
        daily_impressions_low=assessment.daily_impressions_low,
        daily_impressions_high=assessment.daily_impressions_high,
        location_score=assessment.location_score,
    )


def _resolve_create_expiry(body: ContractCreateBody) -> date:
    if body.expiry_unknown:
        return PLACEHOLDER_CONTRACT_EXPIRY
    if body.expiry_date is not None:
        return body.expiry_date
    return PLACEHOLDER_CONTRACT_EXPIRY


def _status_for_expiry(expiry: date) -> ContractStatus:
    if expiry == PLACEHOLDER_CONTRACT_EXPIRY:
        return ContractStatus.active
    if expiry < date.today():
        return ContractStatus.expired
    return ContractStatus.active


def _supabase_storage_client():
    settings = get_settings()
    if not settings.supabase_url or not settings.supabase_service_role_key:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Supabase storage is not configured on backend. "
                "Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY "
                "(or compatible aliases SUPABASE_SERVICE_KEY / SUPABASE_KEY)."
            ),
        )
    return create_client(settings.supabase_url, settings.supabase_service_role_key).storage


def _extract_signed_url(value: object) -> str | None:
    if isinstance(value, str):
        return value or None
    if isinstance(value, dict):
        raw = value.get("signedURL") or value.get("signedUrl")
        return str(raw) if raw else None
    raw = getattr(value, "signedURL", None) or getattr(value, "signedUrl", None)
    return str(raw) if raw else None


def _create_photo_url_for_contract(contract: Contract, *, signed_url_ttl_seconds: int = 86_400) -> str | None:
    if not contract.photo_path:
        return contract.photo_url

    settings = get_settings()
    try:
        storage = _supabase_storage_client()
        signed = storage.from_(settings.contract_photo_bucket).create_signed_url(
            contract.photo_path, signed_url_ttl_seconds
        )
    except Exception:  # noqa: BLE001
        return contract.photo_url
    return _extract_signed_url(signed) or contract.photo_url


async def _get_org_contract(
    db: AsyncSession, membership: MembershipContext, contract_id: str, *, lock: bool = False,
) -> Contract:
    if lock and db.bind.dialect.name == "sqlite":
        # SQLite has no SELECT FOR UPDATE; take its writer lock before reading.
        await db.execute(text("UPDATE contracts SET id = id WHERE 0"))
    query = select(Contract).where(
        Contract.id == contract_id,
        Contract.organization_id == membership.organization_id,
    )
    if lock:
        query = query.with_for_update()
    result = await db.execute(query)
    contract = result.scalar_one_or_none()
    if contract is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Contract not found.")
    return contract


@geocoding_router.post("/{contract_id}/geocode")
async def geocode_contract(
    contract_id: str,
    body: GeocodeConsent,
    membership: MembershipContext = Depends(require_writer),
    db: AsyncSession = Depends(get_db),
) -> dict:
    contract = await _get_org_contract(db, membership, contract_id)
    if has_coordinates(contract):
        raise HTTPException(409, "Umowa ma już współrzędne.")
    city, address = contract.city, contract.location_address
    if not city or not city.strip() or not address or not address.strip():
        raise HTTPException(422, "Uzupełnij miasto i adres.")
    candidates = await search(db, membership.organization_id, city, address)
    return {"city": city, "address": address, "candidates": candidates}


@geocoding_router.post("/{contract_id}/geocode/confirm")
async def confirm_geocode(
    contract_id: str,
    body: GeocodeConfirmation,
    membership: MembershipContext = Depends(require_writer),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object | None]:
    contract = await _get_org_contract(db, membership, contract_id, lock=True)
    if contract.city != body.city or contract.location_address != body.address:
        raise HTTPException(409, "Miasto lub adres uległy zmianie. Wyszukaj adres ponownie.")
    if not contract.city or not contract.city.strip() or not contract.location_address or not contract.location_address.strip():
        raise HTTPException(409, "Uzupełnij miasto i adres.")
    if has_coordinates(contract):
        raise HTTPException(409, "Umowa ma już współrzędne.")
    contract.latitude = Decimal(str(body.latitude))
    contract.longitude = Decimal(str(body.longitude))
    contract.geocode_provider = "nominatim"
    contract.geocode_confirmed_by = membership.user_id
    contract.geocode_confirmed_at = datetime.now(UTC)
    contract.geocode_city = body.city
    contract.geocode_address = body.address
    await db.commit()
    await db.refresh(contract)
    return _contract_to_dict(contract)


router.include_router(geocoding_router)


@router.get("/{contract_id}/location-assessment", response_model=LocationAssessmentResponse)
async def read_location_assessment(
    contract_id: str,
    membership: MembershipContext = Depends(get_current_membership),
    db: AsyncSession = Depends(get_db),
) -> LocationAssessmentResponse:
    contract = await _get_org_contract(db, membership, contract_id)
    return assessment_response(contract, await get_assessment(db, contract))


@router.post("/{contract_id}/location-assessment", response_model=LocationAssessmentResponse)
async def create_location_assessment(
    contract_id: str,
    body: LocationAssessmentConsent,
    membership: MembershipContext = Depends(require_writer),
    db: AsyncSession = Depends(get_db),
) -> LocationAssessmentResponse:
    contract = await _get_org_contract(db, membership, contract_id)
    return await generate_assessment(db, contract, replace_incomplete=body.replace_incomplete)


@router.get("", response_model=ContractsListResponse)
async def list_contracts(
    membership: MembershipContext = Depends(get_current_membership),
    db: AsyncSession = Depends(get_db),
) -> ContractsListResponse:
    contracts_result = await db.execute(
        select(Contract)
        .where(Contract.organization_id == membership.organization_id)
        .order_by(Contract.expiry_date.asc())
        .limit(500)
    )
    contracts = contracts_result.scalars().all()

    assessments_result = await db.execute(
        select(ContractLocationAssessment).where(
            ContractLocationAssessment.organization_id == membership.organization_id,
            ContractLocationAssessment.contract_id.in_([contract.id for contract in contracts]),
        )
    )
    assessments_by_contract = {
        assessment.contract_id: assessment for assessment in assessments_result.scalars().all()
    }

    columns_result = await db.execute(
        select(ContractCustomColumn)
        .where(
            ContractCustomColumn.organization_id == membership.organization_id,
            ContractCustomColumn.is_active.is_(True),
        )
        .order_by(ContractCustomColumn.created_at.asc())
    )
    custom_columns = columns_result.scalars().all()

    values_result = await db.execute(
        select(ContractCustomValue).where(
            ContractCustomValue.organization_id == membership.organization_id,
        )
    )
    values = values_result.scalars().all()
    values_by_contract: dict[str, dict[str, ContractCustomValue]] = {}
    for value in values:
        values_by_contract.setdefault(value.contract_id, {})[value.column_id] = value

    photo_url_by_contract: dict[str, str | None] = {
        contract.id: _create_photo_url_for_contract(contract) for contract in contracts
    }

    return ContractsListResponse(
        custom_columns=[
            ContractCustomColumnItem(
                id=column.id,
                name=column.name,
                prompt_template=column.prompt_template,
                output_type=column.output_type.value,
                is_active=column.is_active,
                created_at=column.created_at.isoformat(),
                updated_at=column.updated_at.isoformat(),
            )
            for column in custom_columns
        ],
        items=[
            {
                **_contract_to_dict(contract, photo_url_override=photo_url_by_contract.get(contract.id)),
                "location_assessment": _location_assessment_summary(
                    contract, assessments_by_contract.get(contract.id),
                ),
                "custom_values": {
                    column_id: ContractCustomValueItem(
                        status=stored_value.status.value,
                        value_text=stored_value.value_text,
                        value_number=_decimal_to_float(stored_value.value_number),
                        error_message=stored_value.error_message,
                        computed_at=stored_value.computed_at.isoformat() if stored_value.computed_at else None,
                    )
                    for column_id, stored_value in values_by_contract.get(contract.id, {}).items()
                },
            }
            for contract in contracts
        ],
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_contract(
    body: ContractCreateBody,
    membership: MembershipContext = Depends(require_writer),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object | None]:
    expiry = _resolve_create_expiry(body)
    contract = Contract(
        # Tenant columns are always set server-side; the body schema has no such fields.
        owner_user_id=membership.user_id,
        organization_id=membership.organization_id,
        advertiser_name=body.advertiser_name.strip(),
        contract_number=body.contract_number.strip() if body.contract_number else None,
        billboard_code=body.billboard_code.strip() if body.billboard_code else None,
        asset_name=body.asset_name.strip() if body.asset_name else None,
        billboard_type=_coerce_billboard_type(body.billboard_type),
        investment_name=body.investment_name.strip() if body.investment_name else None,
        city=body.city.strip() if body.city else None,
        location_address=body.location_address.strip() if body.location_address else None,
        latitude=body.latitude,
        longitude=body.longitude,
        surface_size=body.surface_size.strip() if body.surface_size else None,
        service_provider=body.service_provider,
        service_date_text=body.service_date_text,
        start_date=body.start_date,
        expiry_date=expiry,
        monthly_rent_net=body.monthly_rent_net,
        notes=body.notes.strip() if body.notes else None,
        gps_coordinates_raw=body.gps_coordinates_raw.strip() if body.gps_coordinates_raw else None,
        contract_status=_status_for_expiry(expiry),
    )
    db.add(contract)
    await db.commit()
    await db.refresh(contract)
    return _contract_to_dict(contract)


@router.patch("/{contract_id}")
async def update_contract(
    contract_id: str,
    body: ContractUpdateBody,
    membership: MembershipContext = Depends(require_writer),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object | None]:
    contract = await _get_org_contract(db, membership, contract_id, lock=True)

    updates = body.model_dump(exclude_unset=True)
    location_updates = dict(updates)
    for key in ("city", "location_address", "gps_coordinates_raw"):
        if key in location_updates:
            value = location_updates[key]
            location_updates[key] = value.strip() if value else None
    for key in prepare_location_change(contract, location_updates):
        updates.pop(key, None)

    if "advertiser_name" in updates:
        contract.advertiser_name = updates["advertiser_name"].strip()
    if "contract_number" in updates:
        v = updates["contract_number"]
        contract.contract_number = v.strip() if v else None
    if "billboard_code" in updates:
        v = updates["billboard_code"]
        contract.billboard_code = v.strip() if v else None
    if "asset_name" in updates:
        v = updates["asset_name"]
        contract.asset_name = v.strip() if v else None
    if "billboard_type" in updates:
        contract.billboard_type = _coerce_billboard_type(updates["billboard_type"])
    if "investment_name" in updates:
        v = updates["investment_name"]
        contract.investment_name = v.strip() if v else None
    if "city" in updates:
        v = updates["city"]
        contract.city = v.strip() if v else None
    if "location_address" in updates:
        v = updates["location_address"]
        contract.location_address = v.strip() if v else None
    if "latitude" in updates:
        contract.latitude = updates["latitude"]
    if "longitude" in updates:
        contract.longitude = updates["longitude"]
    if "surface_size" in updates:
        v = updates["surface_size"]
        contract.surface_size = v.strip() if v else None
    if "service_provider" in updates:
        contract.service_provider = updates["service_provider"]
    if "service_date_text" in updates:
        contract.service_date_text = updates["service_date_text"]
    if "start_date" in updates:
        contract.start_date = updates["start_date"]
    if "monthly_rent_net" in updates:
        contract.monthly_rent_net = updates["monthly_rent_net"]
    if "notes" in updates:
        v = updates["notes"]
        contract.notes = v.strip() if v else None
    if "gps_coordinates_raw" in updates:
        v = updates["gps_coordinates_raw"]
        contract.gps_coordinates_raw = v.strip() if v else None

    if "expiry_date" in updates and updates["expiry_date"] is not None:
        contract.expiry_date = updates["expiry_date"]
    elif updates.get("expiry_unknown") is True:
        contract.expiry_date = PLACEHOLDER_CONTRACT_EXPIRY

    contract.contract_status = _status_for_expiry(contract.expiry_date)

    await db.commit()
    await db.refresh(contract)
    return _contract_to_dict(contract)


@router.delete("/{contract_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_contract(
    contract_id: str,
    membership: MembershipContext = Depends(require_writer),
    db: AsyncSession = Depends(get_db),
) -> Response:
    result = await db.execute(
        delete(Contract).where(
            Contract.id == contract_id,
            Contract.organization_id == membership.organization_id,
        )
    )
    await db.commit()
    if result.rowcount == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Contract not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def delete_all_contracts(
    # Wipes the whole organization's portfolio (colleagues' contracts too), so admins only.
    membership: MembershipContext = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await db.execute(delete(Contract).where(Contract.organization_id == membership.organization_id))
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{contract_id}/photo")
async def upload_contract_photo(
    contract_id: str,
    photo: UploadFile = File(...),
    width: int = Form(...),
    height: int = Form(...),
    membership: MembershipContext = Depends(require_writer),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    contract = await _get_org_contract(db, membership, contract_id)

    settings = get_settings()
    if width <= 0 or height <= 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid photo dimensions.")
    if width > settings.contract_photo_max_dimension_px or height > settings.contract_photo_max_dimension_px:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Photo dimensions exceed {settings.contract_photo_max_dimension_px}px.",
        )

    content_type = (photo.content_type or "").lower()
    if content_type not in {"image/jpeg", "image/png", "image/webp"}:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported photo format.")

    raw = await photo.read()
    if not raw:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded photo is empty.")
    if len(raw) > settings.contract_photo_max_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Photo exceeds {settings.contract_photo_max_bytes} bytes.",
        )

    ext = Path(photo.filename or "photo.jpg").suffix.lower()
    if ext not in {".jpg", ".jpeg", ".png", ".webp"}:
        ext = ".jpg"
    object_path = f"{membership.user_id}/{contract.id}/photo-{int(datetime.now(UTC).timestamp())}{ext}"

    storage = _supabase_storage_client()
    if contract.photo_path:
        try:
            storage.from_(settings.contract_photo_bucket).remove([contract.photo_path])
        except Exception:  # noqa: BLE001
            pass
    storage.from_(settings.contract_photo_bucket).upload(
        object_path,
        raw,
        {"content-type": content_type, "upsert": "true"},
    )
    public_url = storage.from_(settings.contract_photo_bucket).get_public_url(object_path)

    contract.photo_path = object_path
    contract.photo_url = public_url
    contract.photo_updated_at = datetime.now(UTC)
    await db.commit()
    return {"photo_url": public_url}


@router.delete("/{contract_id}/photo", status_code=status.HTTP_204_NO_CONTENT)
async def delete_contract_photo(
    contract_id: str,
    membership: MembershipContext = Depends(require_writer),
    db: AsyncSession = Depends(get_db),
) -> Response:
    contract = await _get_org_contract(db, membership, contract_id)
    if contract.photo_path:
        settings = get_settings()
        storage = _supabase_storage_client()
        try:
            storage.from_(settings.contract_photo_bucket).remove([contract.photo_path])
        except Exception:  # noqa: BLE001
            pass
    contract.photo_path = None
    contract.photo_url = None
    contract.photo_updated_at = None
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
