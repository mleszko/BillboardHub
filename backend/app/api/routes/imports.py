from __future__ import annotations

import io
import json
from typing import Any

import pandas as pd
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.membership import MembershipContext, get_current_membership, require_writer
from app.models.models import Contract, ImportColumnMapping, ImportSession, ImportStatus
from app.schemas.imports import (
    CANONICAL_FIELDS,
    ImportExecuteBatchResponse,
    ImportExecuteResponse,
    ImportMappingConfirmationBatchRequest,
    ImportInspectResponse,
    ImportInspectSheet,
    ImportMappingConfirmationRequest,
    ImportMappingProposalBatchResponse,
    ImportMappingProposalResponse,
    ImportTemplatePreset,
    MappingProposal,
    SheetImportExecuteItem,
    SheetMappingProposalItem,
    REQUIRED_IMPORT_FIELDS,
)
from app.services.import_excel import (
    collapse_wide_month_columns,
    list_excel_sheet_info,
    read_tabular_dataframe,
)
from app.services.import_guesser import heuristic_mapping_proposals
from app.services.import_adapters import try_known_adapter
from app.services.import_archive import ARCHIVED_FILE_KEY, archive_uploaded_file
from app.services.import_processor import confirm_mapping_and_import, finish_service_import
from app.services.import_service_sheet import (
    apply_service_sheets, combine_service_summaries, find_service_sheets, read_service_sheet,
)
from app.services.import_templates import IMPORT_TEMPLATE_PRESETS
from app.services.llm_gateway import chat_json_with_fallback

import logging

router = APIRouter(prefix="/imports", tags=["imports"])
logger = logging.getLogger("uvicorn.error")

PROMPT_VERSION = "v1"
LP_COLUMN_TOKENS = frozenset({"l.p", "lp", "l_p", "l p"})


def _to_json_safe_records(df: pd.DataFrame, limit: int | None = None) -> list[dict[str, Any]]:
    safe_df = df.head(limit) if limit is not None else df
    records = safe_df.where(pd.notna(safe_df), None).to_dict(orient="records")
    return json.loads(json.dumps(records, default=str))


def _is_lp_like_column(source_column_name: str) -> bool:
    normalized = (
        source_column_name.strip().lower().replace(".", "").replace("_", " ").replace("-", " ")
    )
    compact = normalized.replace(" ", "")
    return normalized in LP_COLUMN_TOKENS or compact in LP_COLUMN_TOKENS


def _sanitize_lp_contract_number_mapping(proposals: list[MappingProposal]) -> list[MappingProposal]:
    sanitized: list[MappingProposal] = []
    for proposal in proposals:
        if proposal.target_field_name == "contract_number" and _is_lp_like_column(proposal.source_column_name):
            sanitized.append(
                proposal.model_copy(
                    update={
                        "target_field_name": None,
                        "guessed_confidence": 0.0,
                        "guessed_rationale": "Blocked: l.p./lp cannot map to contract_number.",
                        "is_required_target": False,
                    }
                )
            )
            continue
        sanitized.append(proposal)
    return sanitized


def _normalize_sheet_names(sheet_name: str, sheet_names: list[str] | None) -> list[str]:
    cleaned = [s for s in (sheet_names or []) if s and s.strip()]
    if cleaned:
        out: list[str] = []
        seen: set[str] = set()
        for s in cleaned:
            if s not in seen:
                out.append(s)
                seen.add(s)
        return out
    fallback = sheet_name
    return [fallback] if fallback else []


def _all_non_empty_excel_sheets(file_name: str, file_bytes: bytes) -> list[str]:
    lower = file_name.lower()
    if not lower.endswith((".xlsx", ".xls")):
        return []
    sheet_info = list_excel_sheet_info(file_bytes, file_name)
    return [
        sheet["name"]
        for sheet in sheet_info
        if int(sheet.get("row_count", 0)) > 0 and int(sheet.get("column_count", 0)) > 0
    ]


def _contract_model_fields() -> list[str]:
    excluded = {
        "id",
        "owner_user_id",
        "organization_id",
        "created_at",
        "updated_at",
        "source_file_name",
        "source_row_number",
    }
    return [column.name for column in Contract.__table__.columns if column.name not in excluded]


def _build_system_prompt(source_columns: list[str], contract_fields: list[str]) -> str:
    return (
        "Jesteś ekspertem od danych w branży nieruchomości (billboardy). "
        f"Dostałeś listę nagłówków z polskiego pliku Excel: {source_columns}. "
        "Twoim zadaniem jest zmapowanie ich na pola w naszej bazie danych: "
        f"{contract_fields}. "
        "Zwróć wynik w formacie JSON: listę obiektów z polami: "
        "source_column_name, target_field_name, confidence_score, transform_hint."
    )


def _build_user_prompt(sample_rows: list[dict[str, Any]]) -> str:
    return json.dumps(
        {
            "sample_rows": sample_rows[:2],
            "required_fields": sorted(REQUIRED_IMPORT_FIELDS),
            "allowed_target_fields": CANONICAL_FIELDS,
            "rules": [
                "Output strict JSON object with key 'proposals'.",
                "confidence_score must be a float between 0 and 1.",
                "If no mapping is found, set target_field_name to null.",
                "Keep transform_hint concise (e.g. 'dd.mm.yyyy' or null).",
            ],
            "output_schema": {
                "proposals": [
                    {
                        "source_column_name": "string",
                        "target_field_name": "string|null",
                        "confidence_score": "number 0..1",
                        "transform_hint": "string|null",
                    }
                ]
            },
        },
        ensure_ascii=True,
    )


def _fallback_proposals(source_columns: list[str]) -> list[MappingProposal]:
    proposals: list[MappingProposal] = []
    for source_column in source_columns:
        proposals.append(
            MappingProposal(
                source_column_name=source_column,
                target_field_name=None,
                guessed_confidence=0.2,
                guessed_rationale="Fallback used. Manual mapping required.",
                transform_hint=None,
                is_required_target=False,
            )
        )
    return proposals


def _safe_confidence(value: Any) -> float:
    try:
        score = float(value)
    except (TypeError, ValueError):
        return 0.2
    return max(0.0, min(1.0, score))


def _proposal_from_llm_item(item: dict[str, Any]) -> MappingProposal:
    target = item.get("target_field_name")
    if target is not None:
        target = str(target).strip() or None
    return MappingProposal(
        source_column_name=str(item.get("source_column_name", "")),
        target_field_name=target,
        guessed_confidence=_safe_confidence(item.get("confidence_score")),
        guessed_rationale="LLM mapping suggestion.",
        transform_hint=item.get("transform_hint"),
        is_required_target=bool(target and target in REQUIRED_IMPORT_FIELDS),
    )


def _guess_mapping_with_gpt(source_columns: list[str], sample_rows: list[dict[str, Any]]) -> tuple[list[MappingProposal], str, str | None]:
    settings = get_settings()
    if not settings.import_use_llm:
        proposals = heuristic_mapping_proposals(source_columns)
        return _sanitize_lp_contract_number_mapping(proposals), "local-heuristics", "IMPORT_USE_LLM=false — użyto wyłącznie lokalnych heurystyk (bez wysyłki próbek do modelu)."

    # If provider keys are missing or LLM call fails, keep deterministic local mapping
    # instead of returning all columns as unmapped.
    fallback = heuristic_mapping_proposals(source_columns)
    contract_fields = _contract_model_fields()
    system_prompt = _build_system_prompt(source_columns, contract_fields)
    user_prompt = _build_user_prompt(sample_rows)
    try:
        parsed, used_model = chat_json_with_fallback(
            use_case="import",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=0.1,
        )
        proposals = [_proposal_from_llm_item(item) for item in parsed.get("proposals", [])]
        if not proposals:
            return fallback, used_model, "Model returned empty proposals, fallback used."
        return _sanitize_lp_contract_number_mapping(proposals), used_model, None
    except Exception as exc:  # noqa: BLE001
        return _sanitize_lp_contract_number_mapping(fallback), "heuristic-fallback", f"LLM mapping failed, fallback used: {exc}"


async def _archive_upload(user_id: str, file: UploadFile) -> dict[str, Any] | None:
    """Keep the client's original file (best effort) so exports can start from it."""
    file_bytes = await file.read()
    await file.seek(0)
    return await archive_uploaded_file(user_id, file.filename or "uploaded-file", file_bytes)


async def generate_mapping_proposal(
    db: AsyncSession,
    user_id: str,
    file: UploadFile,
    *,
    organization_id: str,
    sheet_name: str = "",
    sheet_names: list[str] | None = None,
    header_row_1based: int = 0,
    skip_rows_before_header: int = 0,
    unpivot_month_columns: bool = False,
    monthly_aggregate: str = "mean",
    archived_file: dict[str, Any] | None = None,
) -> ImportMappingProposalResponse:
    file_bytes = await file.read()
    if not file_bytes:
        raise ValueError("Uploaded file is empty.")

    file_name = file.filename or "uploaded-file"
    lower = file_name.lower()

    selected_sheets = _normalize_sheet_names(sheet_name, sheet_names)
    if not selected_sheets and lower.endswith((".xlsx", ".xls")):
        selected_sheets = _all_non_empty_excel_sheets(file_name, file_bytes)
    if lower.endswith((".xlsx", ".xls")) and not selected_sheets:
        inspected = list_excel_sheet_info(file_bytes, file_name)
        selected_sheets = [
            sheet["name"]
            for sheet in inspected
            if int(sheet.get("row_count", 0)) > 0 and int(sheet.get("column_count", 0)) > 0
        ]
    service_names = find_service_sheets(file_bytes, selected_sheets) if lower.endswith((".xlsx", ".xls")) else set()
    service_sheets = [
        read_service_sheet(file_bytes, name, header_row_1based)
        for name in selected_sheets if name in service_names
    ]
    rental_sheets = [name for name in selected_sheets if name not in service_names]
    service_only = bool(service_sheets) and not rental_sheets
    sheet_arg: str | int | None
    if lower.endswith(".csv"):
        sheet_arg = None
    else:
        if len(rental_sheets) == 1:
            sheet_arg = rental_sheets[0]
        elif not rental_sheets:
            sheet_arg = 0
        else:
            sheet_arg = 0

    if monthly_aggregate not in ("mean", "last", "sum_as_monthly"):
        monthly_aggregate = "mean"

    adapter_result = None if service_only else try_known_adapter(
        file_name, file_bytes, rental_sheets[0] if len(rental_sheets) == 1 else ""
    )
    if service_only:
        source_columns = []
        all_rows = []
        sample_rows = []
        proposals = []
        guessed_by_model = "service-sheet"
        warning = None
        parse_options = {"sheet_names": selected_sheets, "service_only": True}
    elif adapter_result is not None:
        source_columns = adapter_result.source_columns
        all_rows = []
        for row in adapter_result.all_rows:
            merged = dict(row)
            merged["__source_sheet"] = rental_sheets[0] if rental_sheets else adapter_result.parse_options.get("resolved_sheet")
            all_rows.append(merged)
        sample_rows = all_rows[:2]
        proposals = adapter_result.proposals
        guessed_by_model = adapter_result.guessed_by_model
        warning = adapter_result.warning
        parse_options: dict[str, object] = dict(adapter_result.parse_options)
    else:
        dfs: list[pd.DataFrame] = []
        resolved_headers: dict[str, int] = {}
        any_unpivot_applied = False
        source_sheet_names = rental_sheets if rental_sheets else [sheet_arg]  # type: ignore[list-item]
        for s in source_sheet_names:
            current_sheet = s if s not in (None, "") else 0
            df, resolved_header_1based = read_tabular_dataframe(
                file_name,
                file_bytes,
                sheet_name=current_sheet,
                header_row_1based=header_row_1based,
                skip_rows_before_header=max(0, skip_rows_before_header),
            )
            if unpivot_month_columns:
                before_cols = len(df.columns)
                df = collapse_wide_month_columns(df, aggregate=monthly_aggregate)  # type: ignore[arg-type]
                any_unpivot_applied = any_unpivot_applied or before_cols != len(df.columns)
            df = df.dropna(how="all")
            resolved_name = str(current_sheet) if isinstance(current_sheet, int) else current_sheet
            resolved_headers[resolved_name] = resolved_header_1based
            records = _to_json_safe_records(df)
            for row in records:
                row["__source_sheet"] = resolved_name
            if records:
                dfs.append(pd.DataFrame(records))
            elif len(source_sheet_names) == 1:
                dfs.append(df.assign(__source_sheet=resolved_name))

        merged_df = pd.concat(dfs, ignore_index=True, sort=False) if dfs else pd.DataFrame()
        if "__source_sheet" in merged_df.columns:
            source_columns = [str(column) for column in merged_df.columns.tolist() if str(column) != "__source_sheet"]
        else:
            source_columns = [str(column) for column in merged_df.columns.tolist()]
        all_rows = _to_json_safe_records(merged_df)
        sample_rows = all_rows[:2]
        proposals, guessed_by_model, warning = _guess_mapping_with_gpt(source_columns, sample_rows)
        parse_options = {
            "sheet_name": sheet_name.strip() or None,
            "sheet_names": selected_sheets or None,
            "header_row_1based": resolved_headers,
            "header_row_requested": header_row_1based,
            "header_auto": header_row_1based < 1,
            "skip_rows_before_header": skip_rows_before_header,
            "unpivot_month_columns": unpivot_month_columns,
            "unpivot_applied": any_unpivot_applied,
            "monthly_aggregate": monthly_aggregate,
        }

    storage_payload: dict[str, Any] = {
        "source_columns": source_columns,
        "sample_rows": sample_rows,
        "all_rows": all_rows,
        "parse_options": parse_options,
        "service_sheets": service_sheets,
    }
    if archived_file:
        storage_payload[ARCHIVED_FILE_KEY] = archived_file

    import_session = ImportSession(
        owner_user_id=user_id,
        organization_id=organization_id,
        original_file_name=file_name,
        file_type="xlsx" if lower.endswith((".xlsx", ".xls")) else "csv",
        status=ImportStatus.mapped,
        total_rows=int(len(all_rows) + sum(len(s["rows"]) + bool(s["error"]) for s in service_sheets)),
        llm_model=guessed_by_model,
        llm_prompt_version=PROMPT_VERSION,
        storage_path=json.dumps(storage_payload, ensure_ascii=False),
    )
    db.add(import_session)
    await db.flush()

    db.add_all(
        [
            ImportColumnMapping(
                import_session_id=import_session.id,
                owner_user_id=user_id,
                organization_id=organization_id,
                source_column_name=proposal.source_column_name,
                target_field_name=proposal.target_field_name,
                guessed_confidence=proposal.guessed_confidence,
                guessed_rationale=proposal.guessed_rationale,
                transform_hint=proposal.transform_hint,
                is_required_target=proposal.is_required_target,
                confirmed_by_user=False,
                user_override=False,
            )
            for proposal in proposals
        ]
    )

    await db.commit()

    mapped_targets = sorted(
        {
            suggestion.target_field_name
            for suggestion in proposals
            if suggestion.target_field_name
        }
    )
    logger.info(
        "import_guess_summary session_id=%s user_id=%s total_rows=%d columns=%d mapped_targets=%s model=%s",
        import_session.id,
        user_id,
        len(all_rows),
        len(source_columns),
        ",".join(mapped_targets) if mapped_targets else "-",
        guessed_by_model,
    )

    return ImportMappingProposalResponse(
        session_id=import_session.id,
        file_name=import_session.original_file_name,
        owner_user_id=user_id,
        total_rows=import_session.total_rows,
        columns=source_columns,
        mapping_suggestions=proposals,
        guessed_by_model=guessed_by_model,
        warning=warning,
        parse_options=parse_options,
    )


@router.get("/templates", response_model=list[ImportTemplatePreset])
async def list_import_templates(_: MembershipContext = Depends(get_current_membership)) -> list[ImportTemplatePreset]:
    return [ImportTemplatePreset.model_validate(t) for t in IMPORT_TEMPLATE_PRESETS]


@router.post("/inspect", response_model=ImportInspectResponse)
async def inspect_spreadsheet(
    file: UploadFile = File(...),
    _: MembershipContext = Depends(require_writer),
) -> ImportInspectResponse:
    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")
    file_name = file.filename or "uploaded-file"
    lower = file_name.lower()
    if lower.endswith(".csv"):
        df = pd.read_csv(io.BytesIO(file_bytes), header=None, nrows=500)
        sheets = [ImportInspectSheet(name="(CSV)", row_count=int(len(df.index)), column_count=int(len(df.columns)))]
    elif lower.endswith((".xlsx", ".xls")):
        raw = list_excel_sheet_info(file_bytes, file_name)
        sheets = [ImportInspectSheet(name=s["name"], row_count=s["row_count"], column_count=s["column_count"]) for s in raw]
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported file type. Allowed: .csv, .xlsx, .xls",
        )
    return ImportInspectResponse(file_name=file_name, sheets=sheets)


def _form_bool(value: str) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "on")


@router.post("/guess-mapping", response_model=ImportMappingProposalResponse)
async def guess_mapping(
    file: UploadFile = File(...),
    sheet_name: str = Form(""),
    sheet_names: list[str] = Form([]),
    header_row_1based: int = Form(0),
    skip_rows_before_header: int = Form(0),
    unpivot_month_columns: str = Form("false"),
    monthly_aggregate: str = Form("mean"),
    membership: MembershipContext = Depends(require_writer),
    db: AsyncSession = Depends(get_db),
) -> ImportMappingProposalResponse:
    logger.info(
        "import_guess_request user_id=%s organization_id=%s header_row_1based=%d skip_rows_before_header=%d unpivot_month_columns=%s monthly_aggregate=%s",
        membership.user_id,
        membership.organization_id,
        header_row_1based,
        skip_rows_before_header,
        unpivot_month_columns,
        monthly_aggregate,
    )
    try:
        return await generate_mapping_proposal(
            db=db,
            user_id=membership.user_id,
            organization_id=membership.organization_id,
            file=file,
            sheet_name=sheet_name,
            sheet_names=sheet_names,
            header_row_1based=header_row_1based,
            skip_rows_before_header=skip_rows_before_header,
            unpivot_month_columns=_form_bool(unpivot_month_columns),
            monthly_aggregate=monthly_aggregate,
            archived_file=await _archive_upload(membership.user_id, file),
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post("/guess-mapping-batch", response_model=ImportMappingProposalBatchResponse)
async def guess_mapping_batch(
    file: UploadFile = File(...),
    sheet_name: str = Form(""),
    sheet_names: list[str] = Form([]),
    header_row_1based: int = Form(0),
    skip_rows_before_header: int = Form(0),
    unpivot_month_columns: str = Form("false"),
    monthly_aggregate: str = Form("mean"),
    membership: MembershipContext = Depends(require_writer),
    db: AsyncSession = Depends(get_db),
) -> ImportMappingProposalBatchResponse:
    try:
        normalized = _normalize_sheet_names(sheet_name, sheet_names)
        if not normalized:
            normalized = [sheet_name.strip()] if sheet_name.strip() else []
        if not normalized:
            normalized = [""]

        all_items: list[SheetMappingProposalItem] = []
        total_rows = 0
        archived_file = await _archive_upload(membership.user_id, file)
        for single_sheet in normalized:
            proposal = await generate_mapping_proposal(
                db=db,
                user_id=membership.user_id,
                organization_id=membership.organization_id,
                file=UploadFile(
                    file=io.BytesIO(await file.read()),
                    filename=file.filename,
                    headers=file.headers,
                ),
                sheet_name=single_sheet,
                sheet_names=[single_sheet] if single_sheet else [],
                header_row_1based=header_row_1based,
                skip_rows_before_header=skip_rows_before_header,
                unpivot_month_columns=_form_bool(unpivot_month_columns),
                monthly_aggregate=monthly_aggregate,
                archived_file=archived_file,
            )
            total_rows += proposal.total_rows
            all_items.append(SheetMappingProposalItem(sheet_name=single_sheet or "0", proposal=proposal))
            await file.seek(0)

        return ImportMappingProposalBatchResponse(
            file_name=file.filename or "uploaded-file",
            owner_user_id=membership.user_id,
            sheets=all_items,
            total_rows=total_rows,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post("/confirm-mapping", response_model=ImportExecuteResponse)
async def confirm_mapping(
    payload: ImportMappingConfirmationRequest,
    membership: MembershipContext = Depends(require_writer),
    db: AsyncSession = Depends(get_db),
) -> ImportExecuteResponse:
    logger.info(
        "import_confirm_request session_id=%s user_id=%s organization_id=%s mapping_items=%d sheet_overrides=%d",
        payload.session_id,
        membership.user_id,
        membership.organization_id,
        len(payload.mapping),
        len(payload.sheet_overrides),
    )
    try:
        return await confirm_mapping_and_import(
            db=db,
            payload=payload,
            user_id=membership.user_id,
            organization_id=membership.organization_id,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post("/confirm-mapping-batch", response_model=ImportExecuteBatchResponse)
async def confirm_mapping_batch(
    payload: ImportMappingConfirmationBatchRequest,
    membership: MembershipContext = Depends(require_writer),
    db: AsyncSession = Depends(get_db),
) -> ImportExecuteBatchResponse:
    # Merge-only: rows update/create contracts; nothing absent from the file is deleted, because
    # the portfolio is shared by the whole organization. A "replace" mode needs an admin-only
    # dry-run preview and is intentionally not offered here.
    results: list[SheetImportExecuteItem] = []
    sessions: list[tuple[ImportSession, dict[str, Any]]] = []
    try:
        seen: set[str] = set()
        for sheet_payload in payload.sheets:
            if sheet_payload.session_id in seen:
                raise ValueError("Duplicate import session.")
            seen.add(sheet_payload.session_id)
            session = await db.get(ImportSession, sheet_payload.session_id)
            if session is None or session.organization_id != membership.organization_id:
                raise ValueError("Import session not found.")
            try:
                stored = json.loads(session.storage_path or "{}")
            except json.JSONDecodeError as exc:
                raise ValueError("Stored import session payload is invalid JSON.") from exc
            sessions.append((session, stored))

        for sheet_payload in payload.sheets:
            single_request = ImportMappingConfirmationRequest(
                session_id=sheet_payload.session_id,
                mapping=sheet_payload.mapping,
                sheet_overrides=sheet_payload.sheet_overrides,
            )
            result = await confirm_mapping_and_import(
                db=db,
                payload=single_request,
                user_id=membership.user_id,
                organization_id=membership.organization_id,
                commit=False,
                defer_services=True,
            )
            results.append(SheetImportExecuteItem(sheet_name=sheet_payload.sheet_name, result=result))
        all_service_sheets = [sheet for _, stored in sessions for sheet in (stored.get("service_sheets") or [])]
        await db.flush()
        summaries_by_sheet = iter(await apply_service_sheets(db, membership.organization_id, all_service_sheets)) if all_service_sheets else iter([])
        for (session, stored), item in zip(sessions, results):
            sheets = stored.get("service_sheets") or []
            summary = combine_service_summaries([next(summaries_by_sheet) for _ in sheets]) if sheets else None
            await finish_service_import(db, session, stored, item.result, membership.organization_id, summary)
        await db.commit()
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception:
        await db.rollback()
        raise

    summaries = [item.result.service_summary for item in results if item.result.service_summary is not None]
    service_summary = None
    if summaries:
        service_summary = combine_service_summaries(summaries)
    errors_preview = [error for item in results for error in item.result.errors_preview]

    return ImportExecuteBatchResponse(
        owner_user_id=membership.user_id,
        total_rows=sum(item.result.total_rows for item in results),
        valid_rows=sum(item.result.valid_rows for item in results),
        invalid_rows=sum(item.result.invalid_rows for item in results),
        imported_rows=sum(item.result.imported_rows for item in results),
        ambiguous_rows=sum(item.result.ambiguous_rows for item in results),
        sheets=results,
        errors_preview=errors_preview[:10],
        service_summary=service_summary,
    )
