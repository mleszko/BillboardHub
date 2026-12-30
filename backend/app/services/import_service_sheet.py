"""Deterministic, conservative handling of service sheets (never rental rows)."""

from __future__ import annotations

import io
import re
from datetime import date, datetime
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import Contract, ImportRow, ImportSession
from app.schemas.imports import ServiceIssue, ServiceSummary
from app.services.import_adapters.fingerprint import normalize_header_token

_HEADERS = {
    "number": {"lp", "l_p", "nr", "numer"},
    "location": {"lokalizacja", "adres", "adres_lokalizacji", "location_address"},
    "city": {"miasto", "miejscowosc", "city"},
    "surface": {"powierzchnia", "format", "wymiary", "surface_size"},
    "provider": {
        "serwis", "wykonawca", "firma", "firma_serwisowa", "firma_przeklejajaca",
        "firma_wyklejajaca", "wykonawca_przeklejki", "kto_przekleja", "przekleja", "service_provider",
    },
    "date": {
        "data", "data_przeklejki", "data_przeklejenia", "data_wyklejenia",
        "data_planowanej_przeklejki", "termin_przeklejki", "data_serwisu", "service_date_text",
    },
}
_DATE_LIKE = re.compile(r"^\s*(?:\d{1,4}[./-]\d{1,2}[./-]\d{1,4}|\d{4}-\d{2}-\d{2})")
_SERVICE_NAME = re.compile(r"^przeklej(?:ki|ka)(?![^\W\d_])")
_SERVICE_SIGNATURE = {
    "data_przeklejki", "data_przeklejenia", "data_wyklejenia", "data_planowanej_przeklejki",
    "termin_przeklejki", "firma_przeklejajaca", "firma_wyklejajaca", "wykonawca_przeklejki",
}
_RENTAL_PREFIXES = (
    "klient", "reklamodawca", "najemca", "wynajmujacy", "czas_trwania", "koszt", "czynsz",
    "kwota", "numer_umowy", "data_zakonczenia", "koniec_umowy", "advertiser", "expiry",
)


def is_service_sheet(name: str) -> bool:
    return bool(_SERVICE_NAME.match(name.strip().casefold()))


def _present(value: Any) -> bool:
    return value is not None and not pd.isna(value) and bool(str(value).strip())


def _has_service_signature(headers: list[Any]) -> bool:
    tokens = {normalize_header_token(value) for value in headers if _present(value)}
    return bool(tokens & _SERVICE_SIGNATURE) and not any(
        token.startswith(_RENTAL_PREFIXES) for token in tokens
    )


def is_service_row(raw: dict[str, Any]) -> bool:
    return is_service_sheet(str(raw.get("__source_sheet") or "")) or _has_service_signature(list(raw))


def find_service_sheets(file_bytes: bytes, sheet_names: list[str]) -> set[str]:
    found = {name for name in sheet_names if is_service_sheet(name)}
    others = [name for name in sheet_names if name not in found]
    if not others:
        return found
    workbook = pd.ExcelFile(io.BytesIO(file_bytes))
    for name in others:
        if name not in workbook.sheet_names:
            continue
        frame = pd.read_excel(workbook, sheet_name=name, header=None, nrows=35, dtype=object)
        if any(_has_service_signature(row.tolist()) for _, row in frame.iterrows()):
            found.add(name)
    return found


def _text(value: Any) -> str | None:
    if not _present(value):
        return None
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def read_service_sheet(file_bytes: bytes, sheet: str, requested_header: int) -> dict[str, Any]:
    frame = pd.read_excel(io.BytesIO(file_bytes), sheet_name=sheet, header=None, dtype=object, keep_default_na=False)
    candidates = ([requested_header - 1] if requested_header > 0 else []) + list(range(min(35, len(frame))))
    header_index = None
    positions: dict[str, int] = {}
    for index in candidates:
        if index < 0 or index >= len(frame):
            continue
        found: dict[str, list[int]] = {}
        for col, cell in enumerate(frame.iloc[index]):
            token = normalize_header_token(cell) if _present(cell) else ""
            for field, aliases in _HEADERS.items():
                if token in aliases:
                    found.setdefault(field, []).append(col)
        if {"location", "provider", "date"} <= found.keys() and all(len(v) == 1 for v in found.values()):
            header_index = index
            positions = {key: value[0] for key, value in found.items()}
            break
    if header_index is None:
        return {"sheet": sheet, "rows": [], "error": "Brak wymaganych nagłówków arkusza przeklejek lub są niejednoznaczne."}

    headers = frame.iloc[header_index].tolist()
    number_col = positions.get("number")
    if (
        "city" not in positions and number_col is not None
        and positions["location"] == number_col + 2 and not _present(headers[number_col + 1])
    ):
        positions["city"] = number_col + 1
    city_col = positions.get("city")
    rows = []
    for index in range(header_index + 1, len(frame)):
        cells = frame.iloc[index].tolist()
        filled = [cell for cell in cells if _present(cell)]
        if not filled or (len(filled) == 1 and isinstance(filled[0], str)):
            continue
        values = {field: cells[col] for field, col in positions.items()}
        invalid = any(
            _present(cell) and not _present(headers[col]) and col != city_col
            for col, cell in enumerate(cells)
        )
        invalid |= not _present(values.get("location"))
        invalid |= not (_present(values.get("provider")) or _present(values.get("date")))
        invalid |= any(
            _present(values.get(field)) and not isinstance(values[field], str)
            for field in ("location", "city", "surface", "provider")
        )
        invalid |= _present(values.get("date")) and not isinstance(values["date"], (str, date, datetime))
        if "number" in values:
            number = values["number"]
            invalid |= not _present(number) or isinstance(number, bool) or not (
                isinstance(number, (int, float)) and float(number).is_integer()
                or isinstance(number, str) and number.strip().isdigit()
            )
        provider = _text(values.get("provider"))
        invalid |= bool(provider and _DATE_LIKE.match(provider))
        rows.append({
            "row": index + 1,
            "invalid": bool(invalid),
            **{field: _text(value) for field, value in values.items()},
        })
    return {"sheet": sheet, "rows": rows, "error": None}


def _key(value: str | None) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().casefold())


def _location(value: str | None) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[,.]+", " ", _key(value))).strip()


async def classify_service_origins(
    db: AsyncSession, organization_id: str, contracts: list[Contract]
) -> tuple[set[str], set[str]]:
    """Return proven service contracts and contracts with uncertain legacy provenance."""
    history = await db.execute(
        select(ImportSession.original_file_name, ImportRow.source_row_number, ImportRow.raw_payload, ImportRow.contract_id)
        .join(ImportSession, ImportSession.id == ImportRow.import_session_id)
        .where(ImportSession.organization_id == organization_id, ImportRow.organization_id == organization_id)
    )
    linked: dict[str, list[bool]] = {}
    possible_service_keys: set[tuple[str, int]] = set()
    for filename, row_number, raw, contract_id in history:
        service = isinstance(raw, dict) and is_service_row(raw)
        if service:
            possible_service_keys.add((filename, row_number))
        if contract_id:
            linked.setdefault(contract_id, []).append(service)
    proven = {contract_id for contract_id, origins in linked.items() if all(origins)}
    uncertain = {
        contract.id for contract in contracts
        if contract.id not in linked
        and (contract.source_file_name, contract.source_row_number) in possible_service_keys
    }
    return proven, uncertain


async def apply_service_sheets(
    db: AsyncSession, organization_id: str, sheets: list[dict[str, Any]]
) -> list[ServiceSummary]:
    summaries = [ServiceSummary() for _ in sheets]
    contracts = (await db.scalars(
        select(Contract).where(Contract.organization_id == organization_id).with_for_update()
    )).all()
    service_ids, uncertain_ids = await classify_service_origins(db, organization_id, contracts)
    candidates: dict[str, list[Contract]] = {}
    for contract in contracts:
        if contract.id in service_ids:
            continue
        key = _location(contract.location_address)
        if key:
            candidates.setdefault(key, []).append(contract)

    def issue(summary: ServiceSummary, category: str, sheet: str, row: int | None, reason: str) -> None:
        setattr(summary, category, getattr(summary, category) + 1)
        summary.issues.append(ServiceIssue(sheet=sheet, row=row, reason=reason))

    pending: dict[str, list[tuple[Contract, str, dict[str, Any], ServiceSummary]]] = {}
    for sheet, summary in zip(sheets, summaries):
        name = sheet["sheet"]
        if sheet.get("error"):
            issue(summary, "invalid", name, None, sheet["error"])
        for row in sheet["rows"]:
            number = row["row"]
            if row["invalid"]:
                issue(summary, "invalid", name, number, "Nieprawidłowy lub przesunięty wiersz przeklejki.")
                continue
            matches = candidates.get(_location(row["location"]), [])
            if not matches:
                issue(summary, "unmatched", name, number, "Brak umowy najmu w tej lokalizacji.")
                continue
            matches = [
                contract for contract in matches
                if not any(
                    _key(row.get(field)) and _key(getattr(contract, attr))
                    and _key(row[field]) != _key(getattr(contract, attr))
                    for field, attr in (("city", "city"), ("surface", "surface_size"))
                )
            ]
            if not matches:
                issue(summary, "conflicts", name, number, "Miasto lub powierzchnia nie zgadza się z umową.")
                continue
            if len(matches) != 1:
                issue(summary, "ambiguous", name, number, "Kilka umów pasuje do tej lokalizacji.")
                continue
            contract = matches[0]
            if contract.id in uncertain_ids:
                issue(summary, "ambiguous", name, number, "Nie można potwierdzić, czy rekord jest umową najmu.")
                continue
            pending.setdefault(contract.id, []).append((contract, name, row, summary))

    for group in pending.values():
        if any(
            len({_key(row[field]) for _, _, row, _ in group if _key(row[field])}) > 1
            for field in ("provider", "date")
        ):
            for _, name, row, summary in group:
                issue(summary, "conflicts", name, row["row"], "Wiersze przeklejek dla tej umowy są sprzeczne.")
            continue
        for contract, name, row, summary in group:
            number = row["row"]
            values = {
                field: value for field, value in
                {"service_provider": row["provider"], "service_date_text": row["date"]}.items()
                if _key(value)
            }
            if any(
                _key(getattr(contract, field)) and _key(getattr(contract, field)) != _key(value)
                for field, value in values.items()
            ):
                issue(summary, "conflicts", name, number, "Dane przeklejki są sprzeczne z zapisanymi danymi.")
                continue
            for field, value in values.items():
                if not _key(getattr(contract, field)):
                    setattr(contract, field, value)
            summary.matched += 1
    return summaries


def combine_service_summaries(summaries: list[ServiceSummary]) -> ServiceSummary:
    return ServiceSummary(
        **{field: sum(getattr(summary, field) for summary in summaries)
           for field in ("matched", "unmatched", "ambiguous", "invalid", "conflicts")},
        issues=[issue for summary in summaries for issue in summary.issues],
    )
