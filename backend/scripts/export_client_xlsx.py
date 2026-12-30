"""Read-only monthly export of a client's contracts as .xlsx (for e-mailing on the 1st).

The client's own workbook (archived when they uploaded it) is the base and stays untouched;
only sheets prefixed "BH" are appended with what the app added or changed since that import:
    BH info, BH dodane w aplikacji, BH zmienione po imporcie, BH ID i zdjęcia
Without a base file the output is a single "Umowy" sheet with every contract.

Usage (from backend/):
    python -m scripts.export_client_xlsx --org-id <uuid> [--name "Firma"]
    python -m scripts.export_client_xlsx --client "Firma" [--base-file base.xlsx]
    python -m scripts.export_client_xlsx --owner-id <uuid> [--owner-id <uuid> ...] [--name "Firma"]

--org-id requires an organization with members. It selects both contracts and imports by
organization_id, never by owner, and cannot be combined with --client or --owner-id.
Client -> owner_user_id mapping is read from the BILLBOARDHUB_CLIENTS env var (JSON)
or from scripts/clients.json (see scripts/clients.example.json).
Exit code 2: invalid arguments/scope (no file) or an unusable archived original (database-only file).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import os
import re
import sys
import warnings
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import Column, Table, inspect, select
from sqlalchemy.engine import Connection
from sqlalchemy.exc import NoSuchTableError
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.models.models import Contract, ImportSession, ImportStatus, Organization, OrganizationMember
from app.services.import_archive import archived_file_from_session, download_archived_file

CLIENTS_FILE = Path(__file__).resolve().parent / "clients.json"
LOCAL_TZ = ZoneInfo("Europe/Warsaw")
SHEET_NAME = "Umowy"
BH_INFO = "BH info"
BH_ADDED = "BH dodane w aplikacji"
BH_CHANGED = "BH zmienione po imporcie"
BH_IDS = "BH ID i zdjęcia"
# The importer stamps updated_at a moment after completed_at; edits inside this window are not "changes".
CHANGE_TOLERANCE = timedelta(minutes=2)
BH_TAB_COLOR = "1F4E78"

# (header, width) — first block mirrors the input workbook column order.
COLUMNS: list[tuple[str, int]] = [
    ("l.p.", 6),
    ("miasto", 16),
    ("lokalizacja", 40),
    ("uwagi", 40),
    ("powierzchnia", 18),
    ("wynajmujący", 28),
    ("osoba kontaktowa", 24),
    ("telefon osoby kontaktowej", 20),
    ("e-mail osoby kontaktowej", 28),
    ("czas trwania umowy", 24),
    ("koszt miesięczny netto", 14),
    ("koszt za cały okres trwania umowy", 16),
    ("inwestycja", 20),
    ("koordynaty GPS", 22),
    ("firma serwisująca", 28),
    ("termin serwisu", 24),
    ("contract_id", 38),
    ("owner_user_id", 38),
    ("photo_path", 40),
    ("photo_url", 40),
    ("created_at", 19),
    ("updated_at", 19),
]

# Compact list of every contract: ties original rows (city + location) to IDs, photos and changes.
ID_COLUMNS: list[tuple[str, int]] = [
    ("contract_id", 38),
    ("miasto", 16),
    ("lokalizacja", 40),
    ("wynajmujący", 28),
    ("firma serwisująca", 28),
    ("termin serwisu", 24),
    ("zmiana", 22),
    ("źródło", 28),
    ("owner_user_id", 38),
    ("photo_path", 40),
    ("photo_url", 40),
    ("created_at", 19),
    ("updated_at", 19),
]

# Parts openpyxl may not carry over 1:1 when it re-saves the client's workbook.
LOSSY_PARTS: list[tuple[str, str]] = [
    ("xl/charts/", "wykresy"),
    ("xl/drawings/drawing", "obrazy i kształty"),
    ("xl/slicers/", "slicery"),
    ("xl/threadedComments/", "komentarze wątkowe (zostają jako zwykłe komentarze)"),
]


@dataclass
class ImportInfo:
    file_name: str
    completed_at: datetime | None
    archived_file: dict | None


def load_clients() -> dict[str, list[str]]:
    raw = os.environ.get("BILLBOARDHUB_CLIENTS")
    if not raw and CLIENTS_FILE.exists():
        raw = CLIENTS_FILE.read_text(encoding="utf-8")
    if not raw:
        return {}
    data = json.loads(raw)
    return {
        str(name): [str(v) for v in (ids if isinstance(ids, list) else [ids])]
        for name, ids in data.items()
    }


def slugify(value: str, fallback: str = "client") -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_")
    return slug or fallback


def _fmt_date(value: date | None) -> str:
    return value.strftime("%d.%m.%Y") if value else ""


def _contract_period(contract: Contract) -> str:
    if contract.start_date and contract.expiry_date:
        return f"{_fmt_date(contract.start_date)}-{_fmt_date(contract.expiry_date)}"
    return _fmt_date(contract.expiry_date)


def _local_naive(value: datetime | None) -> datetime | None:
    # openpyxl cannot store tz-aware datetimes; SQLite returns naive UTC.
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(LOCAL_TZ).replace(tzinfo=None)


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _num(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


def _clean(value: object) -> object:
    # Control characters copied from Excel cells make openpyxl raise IllegalCharacterError.
    return ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value


def contract_row(index: int, c: Contract) -> list[object]:
    return [
        _clean(v)
        for v in (
            index,
            c.city,
            c.location_address,
            c.notes,
            c.surface_size,
            c.property_owner_name,
            c.contact_person,
            c.contact_phone,
            c.contact_email,
            _contract_period(c),
            _num(c.monthly_rent_net),
            _num(c.total_contract_value_net),
            c.investment_name,
            c.gps_coordinates_raw,
            c.service_provider,
            c.service_date_text,
            c.id,
            c.owner_user_id,
            c.photo_path,
            c.photo_url,
            _local_naive(c.created_at),
            _local_naive(c.updated_at),
        )
    ]


def id_row(c: Contract, change: str) -> list[object]:
    return [
        _clean(v)
        for v in (
            c.id,
            c.city,
            c.location_address,
            c.property_owner_name,
            c.service_provider,
            c.service_date_text,
            change,
            c.source_file_name or "aplikacja",
            c.owner_user_id,
            c.photo_path,
            c.photo_url,
            _local_naive(c.created_at),
            _local_naive(c.updated_at),
        )
    ]


def _fill_sheet(ws, columns: list[tuple[str, int]], rows: list[list[object]], *, freeze: str = "B2") -> None:
    ws.append([name for name, _ in columns])
    header_fill = PatternFill("solid", fgColor="DDEBF7")
    for idx, (_, width) in enumerate(columns, start=1):
        cell = ws.cell(row=1, column=idx)
        cell.font = Font(bold=True)
        cell.fill = header_fill
        ws.column_dimensions[get_column_letter(idx)].width = width

    for row in rows:
        ws.append(row)

    money_cols = [i for i, (n, _) in enumerate(columns) if n.startswith("koszt")]
    dt_cols = [i for i, (n, _) in enumerate(columns) if n in {"created_at", "updated_at"}]
    for row in ws.iter_rows(min_row=2):
        for col in money_cols:
            row[col].number_format = "#,##0.00"
        for col in dt_cols:
            row[col].number_format = "yyyy-mm-dd hh:mm"

    ws.freeze_panes = freeze
    ws.auto_filter.ref = ws.dimensions


def build_workbook(contracts: list[Contract]) -> Workbook:
    """Database-only fallback: one sheet with every contract."""
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_NAME
    _fill_sheet(ws, COLUMNS, [contract_row(i, c) for i, c in enumerate(contracts, start=1)])
    return wb


def split_changes(
    contracts: list[Contract], import_completed_at: datetime | None
) -> tuple[list[Contract], list[Contract]]:
    """Return (created in the app, imported from the file but edited after that import)."""
    added = [c for c in contracts if not c.source_file_name]
    if import_completed_at is None:
        return added, []
    threshold = _utc(import_completed_at) + CHANGE_TOLERANCE
    changed = [c for c in contracts if c.source_file_name and _utc(c.updated_at) > threshold]
    return added, changed


def lossy_parts(base_bytes: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(base_bytes)) as zf:
        names = zf.namelist()
    return [label for prefix, label in LOSSY_PARTS if any(n.startswith(prefix) for n in names)]


def _unique_sheet_name(wb: Workbook, name: str) -> str:
    candidate, n = name, 2
    while candidate in wb.sheetnames:
        suffix = f" ({n})"
        candidate = f"{name[: 31 - len(suffix)]}{suffix}"
        n += 1
    return candidate


def _add_info_sheet(wb: Workbook, rows: list[tuple[str, object]]) -> None:
    ws = wb.create_sheet(_unique_sheet_name(wb, BH_INFO))
    ws.sheet_properties.tabColor = BH_TAB_COLOR
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 110
    for label, value in rows:
        ws.append([label, value])
    for row in ws.iter_rows():
        row[0].font = Font(bold=True)
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")


def build_workbook_from_base(
    base_bytes: bytes,
    base_name: str,
    contracts: list[Contract],
    last_import: ImportInfo | None,
    client_name: str,
) -> tuple[Workbook, list[Contract], list[Contract], list[str]]:
    """Open the client's workbook untouched and append the "BH" sheets.

    Returns (workbook, added, changed, notes about anything that may not survive the re-save).
    """
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        wb = load_workbook(io.BytesIO(base_bytes))
    notes = [f"openpyxl: {message}" for message in sorted({str(w.message) for w in caught})]
    lost = lossy_parts(base_bytes)
    if lost:
        notes.append("elementy oryginału, które mogą nie przenieść się 1:1: " + ", ".join(lost))

    # openpyxl drops cached formula results; Excel recomputes everything when the file is opened.
    wb.calculation.fullCalcOnLoad = True

    import_completed_at = last_import.completed_at if last_import else None
    added, changed = split_changes(contracts, import_completed_at)
    added_ids = {c.id for c in added}
    changed_ids = {c.id for c in changed}

    last_import_label = "brak danych"
    if last_import and import_completed_at:
        last_import_label = f"{_local_naive(import_completed_at):%Y-%m-%d %H:%M} ({last_import.file_name})"
    info_rows: list[tuple[str, object]] = [
        ("Klient", client_name),
        ("Data eksportu", f"{datetime.now(LOCAL_TZ):%Y-%m-%d %H:%M}"),
        ("Plik bazowy", f"{base_name} (SHA-256 {hashlib.sha256(base_bytes).hexdigest()[:12]})"),
        ("Ostatni import w aplikacji", last_import_label),
        ("Umowy w bazie", len(contracts)),
        ("Dodane w aplikacji", len(added)),
        ("Zmienione po imporcie", len(changed)),
        ("", ""),
        ("Jak czytać ten plik", "Arkusze bez prefiksu „BH” to oryginalny plik klienta - nie zostały zmienione."),
        ("", "Arkusze „BH …” dopisał system BillboardHub: umowy dodane w aplikacji, zmienione po imporcie oraz ID umów i zdjęcia."),
        ("", "Formuły w oryginalnych arkuszach przeliczą się po otwarciu pliku w Excelu; podgląd w poczcie lub na telefonie może pokazywać puste komórki."),
        ("", "Umowy usunięte w aplikacji po imporcie nie są oznaczone w oryginalnych arkuszach."),
    ]
    info_rows += [("Uwaga", note) for note in notes]
    _add_info_sheet(wb, info_rows)

    for title, group in ((BH_ADDED, added), (BH_CHANGED, changed)):
        ws = wb.create_sheet(_unique_sheet_name(wb, title))
        ws.sheet_properties.tabColor = BH_TAB_COLOR
        _fill_sheet(ws, COLUMNS, [contract_row(i, c) for i, c in enumerate(group, start=1)])

    ws = wb.create_sheet(_unique_sheet_name(wb, BH_IDS))
    ws.sheet_properties.tabColor = BH_TAB_COLOR
    _fill_sheet(
        ws,
        ID_COLUMNS,
        [
            id_row(
                c,
                "dodana w aplikacji" if c.id in added_ids else "zmieniona po imporcie" if c.id in changed_ids else "",
            )
            for c in contracts
        ],
        freeze="A2",
    )
    return wb, added, changed, notes


def load_base_file(base_file: str | None, last_import: ImportInfo | None) -> tuple[bytes | None, str, str | None]:
    """Return (bytes, display name, problem). bytes is None when no base file is available."""
    if base_file:
        path = Path(base_file)
        return path.read_bytes(), path.name, None
    pointer = last_import.archived_file if last_import else None
    if not pointer:
        return None, "", None
    name = pointer.get("file_name") or Path(pointer["path"]).name
    try:
        return download_archived_file(pointer["bucket"], pointer["path"]), name, None
    except Exception as exc:  # noqa: BLE001
        return None, name, f"cannot download archived original {pointer['bucket']}/{pointer['path']}: {exc}"


class ExportScopeError(ValueError):
    """The requested scope cannot be resolved safely."""


def _existing_columns(sync_conn: Connection, table: Table, required: tuple[str, ...] = ()) -> list[Column]:
    """Model columns that exist in the DB, so the export works before/after schema migrations."""
    try:
        present = {col["name"] for col in inspect(sync_conn).get_columns(table.name)}
    except NoSuchTableError:
        if not required:
            raise
        present = set()
    for name in required:
        if name not in present:
            raise ExportScopeError(f"--org-id requires the organizations schema (missing {table.name}.{name})")
    return [col for col in table.c if col.name in present]


def _require_organization(sync_conn: Connection, org_id: str) -> str:
    _existing_columns(sync_conn, Organization.__table__, ("id", "name"))
    _existing_columns(sync_conn, OrganizationMember.__table__, ("organization_id",))
    has_members = select(1).where(OrganizationMember.organization_id == Organization.id).exists()
    org = sync_conn.execute(
        select(Organization.name, has_members.label("has_members")).where(Organization.id == org_id)
    ).first()
    if org is None:
        raise ExportScopeError(f"Unknown organization for --org-id {org_id!r}")
    if not org.has_members:
        raise ExportScopeError(f"Cannot export --org-id {org_id!r}: organization has no members")
    return org.name


async def fetch_data(
    database_url: str, owner_ids: list[str], *, org_id: str | None = None
) -> tuple[list[Contract], ImportInfo | None, str | None]:
    engine = create_async_engine(database_url, future=True)
    sessions = ImportSession.__table__
    org_name = None
    try:
        async with engine.connect() as conn:
            required = ("organization_id",) if org_id is not None else ()
            contract_cols = await conn.run_sync(_existing_columns, Contract.__table__, required)
            session_cols = await conn.run_sync(_existing_columns, sessions, required)
            if org_id is not None:
                org_name = await conn.run_sync(_require_organization, org_id)
                contract_scope = Contract.organization_id == org_id
                session_scope = sessions.c.organization_id == org_id
            else:
                contract_scope = Contract.owner_user_id.in_(owner_ids)
                session_scope = sessions.c.owner_user_id.in_(owner_ids)

            result = await conn.execute(
                select(*contract_cols)
                .where(contract_scope)
                .order_by(Contract.city, Contract.location_address, Contract.id)
            )
            contracts = [Contract(**dict(row._mapping)) for row in result]
            last = (
                await conn.execute(
                    select(*session_cols)
                    .where(
                        session_scope,
                        sessions.c.status == ImportStatus.completed,
                        sessions.c.completed_at.is_not(None),
                    )
                    .order_by(sessions.c.completed_at.desc())
                    .limit(1)
                )
            ).first()
    finally:
        await engine.dispose()

    last_import = None
    if last is not None:
        last_import = ImportInfo(
            file_name=last.original_file_name,
            completed_at=last.completed_at,
            archived_file=archived_file_from_session(last.storage_path),
        )
    return contracts, last_import, org_name


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--org-id", type=str.strip, action="append", help="One organization ID (exclusive)")
    parser.add_argument("--client", help="Client name from BILLBOARDHUB_CLIENTS / scripts/clients.json")
    parser.add_argument("--owner-id", action="append", default=[], help="owner_user_id (repeatable)")
    parser.add_argument("--name", help="Override the label in the file name and BH info")
    parser.add_argument("--out-dir", default="exports", help="Output directory (default: exports/)")
    parser.add_argument("--month", help="Label YYYY-MM for the file name (default: current month)")
    parser.add_argument(
        "--base-file",
        help="Local .xlsx to start from instead of the archived original of the latest import",
    )
    parser.add_argument(
        "--require-base",
        action="store_true",
        help="Fail instead of writing a database-only snapshot when the original is unavailable",
    )
    args = parser.parse_args(argv)

    org_id = None
    if args.org_id is not None:
        if args.client is not None or args.owner_id:
            parser.error("--org-id cannot be combined with --client or --owner-id")
        if len(args.org_id) != 1 or not args.org_id[0]:
            parser.error("Provide exactly one non-blank --org-id")
        org_id = args.org_id[0]

    owner_ids = list(args.owner_id)
    name = args.name or args.client
    if args.client:
        clients = load_clients()
        if args.client not in clients:
            known = ", ".join(sorted(clients)) or "(none configured)"
            parser.error(f"Unknown client {args.client!r}. Known: {known}")
        owner_ids += clients[args.client]
    if org_id is None and not owner_ids:
        parser.error("Provide --org-id, --client or at least one --owner-id")
    if args.base_file and not Path(args.base_file).is_file():
        parser.error(f"--base-file not found: {args.base_file}")

    month = args.month or datetime.now(LOCAL_TZ).strftime("%Y-%m")
    try:
        contracts, last_import, org_name = asyncio.run(
            fetch_data(get_settings().database_url, owner_ids, org_id=org_id)
        )
    except ExportScopeError as exc:
        parser.error(str(exc))

    if org_id is not None:
        name = (args.name or "").strip() or (org_name or "").strip()
        if not slugify(name, fallback="") or name.startswith("="):
            name = f"org_{org_id}"

    base_bytes, base_name, problem = load_base_file(args.base_file, last_import)
    built = None
    if base_bytes is not None:
        try:
            built = build_workbook_from_base(base_bytes, base_name, contracts, last_import, name or "client")
        except Exception as exc:  # noqa: BLE001
            reason = f"{base_name!r} is not a readable .xlsx ({exc})"
            if args.base_file:
                parser.error(f"--base-file {reason}")
            problem = f"archived original {reason}"

    if built is None and args.require_base:
        print(f"Error: {problem or 'no archived original workbook for the latest import'}", file=sys.stderr)
        return 2

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{slugify(name or 'client')}_{month}.xlsx"
    if built:
        wb, added, changed, notes = built
        wb.save(out_path)
        print(f"Wrote {out_path}")
        print(
            f"Base: {base_name} | contracts={len(contracts)} "
            f"added_in_app={len(added)} changed_after_import={len(changed)}"
        )
        for note in notes:
            print(f"Note: {note}", file=sys.stderr)
    else:
        reason = problem or (
            "no archived original workbook for the latest import "
            "(pass --base-file PATH to start from the client's file)"
        )
        print(f"Warning: database-only snapshot - {reason}", file=sys.stderr)
        build_workbook(contracts).save(out_path)
        scope = f"organization {org_id}" if org_id is not None else f"{len(owner_ids)} owner(s)"
        print(f"Wrote {len(contracts)} contracts for {scope} -> {out_path}")
    return 2 if problem else 0


if __name__ == "__main__":
    sys.exit(main())
