from __future__ import annotations

import json
from datetime import datetime
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from alembic import command
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from app.main import app
from app.models.models import Contract, ImportRow, ImportRowStatus, ImportSession, ImportStatus
from app.services.import_service_sheet import find_service_sheets, read_service_sheet
from tests.conftest import _db_path, migration_config, set_membership


def _bytes(workbook: Workbook) -> bytes:
    out = BytesIO()
    workbook.save(out)
    return out.getvalue()


def _service(workbook: Workbook):
    ws = workbook.create_sheet(" PrZeKlEjKi ")
    ws.append([None, "L.p.", "Miasto", "Lokalizacja", "Powierzchnia", "Serwis", "Data przeklejki"])
    return ws


def _upload(client, user, workbook, sheets, *, batch=False):
    return client.post(
        "/imports/guess-mapping-batch" if batch else "/imports/guess-mapping",
        headers={"x-dev-user-id": user},
        files={"file": ("synthetic.xlsx", _bytes(workbook), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"sheet_names": sheets, "header_row_1based": "1"},
    )


def _confirm(client, user, proposal):
    return client.post(
        "/imports/confirm-mapping",
        headers={"x-dev-user-id": user},
        json={"session_id": proposal["session_id"], "mapping": proposal["mapping_suggestions"]},
    )


def _create(client, user, address, **extra):
    response = client.post(
        "/contracts", headers={"x-dev-user-id": user},
        json={"advertiser_name": "Rental", "location_address": address, "expiry_date": "2028-01-01", **extra},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_service_diagnostics_dates_scoping_and_shifted_rows(monkeypatch):
    monkeypatch.setattr("app.api.routes.imports._guess_mapping_with_gpt", lambda *args: (_ for _ in ()).throw(AssertionError("LLM")))
    with TestClient(app) as client:
        set_membership("service-owner")
        set_membership("service-other")
        headers = {"x-dev-user-id": "service-owner"}
        first = _create(client, "service-owner", "Street 1", city="Town", surface_size="3x2")
        _create(client, "service-owner", "Street 2")
        _create(client, "service-owner", "Street 2")
        _create(client, "service-owner", "Street 3", city="Other")
        _create(client, "service-owner", "Placeholder", expiry_date=None, expiry_unknown=True,
                advertiser_name="DO_UZUPELNIENIA")
        _create(client, "service-other", "Foreign")

        wb = Workbook()
        wb.active.title = "Unused"
        ws = _service(wb)
        ws.append([None, 1, "Town", " Street 1 ", "3x2", "Provider", datetime(2026, 12, 30)])
        ws.append([None, 2, "Town", "Street 2", "3x2", "Provider", "wiosna / 2027"])
        ws.append([None, 3, "Town", "Street 3", "3x2", "Provider", "wiosna / 2027"])
        ws.append([None, 4, "Town", "Foreign", "3x2", "Provider", "wiosna / 2027"])
        ws.append([None, 5, "Town", "Placeholder", "3x2", "Provider", "wiosna / 2027"])
        ws.cell(36, 3, "Non-data label")
        for row in (37, 38):
            ws.cell(row, 1, row)
            ws.cell(row, 2, "Town")
            ws.cell(row, 3, "Shifted location")
            ws.cell(row, 4, "3x2")
            ws.cell(row, 6, "Provider")

        proposal = _upload(client, "service-owner", wb, [" PrZeKlEjKi "])
        assert proposal.status_code == 200, proposal.text
        response = _confirm(client, "service-owner", proposal.json())
        assert response.status_code == 200, response.text
        summary = response.json()["service_summary"]
        assert {k: summary[k] for k in ("matched", "unmatched", "ambiguous", "invalid", "conflicts")} == {
            "matched": 2, "unmatched": 1, "ambiguous": 1, "invalid": 2, "conflicts": 1,
        }
        assert {i["row"] for i in summary["issues"] if "przesunięty" in i["reason"]} == {37, 38}
        assert response.json()["ambiguous_rows"] == 0
        item = next(c for c in client.get("/contracts", headers=headers).json()["items"] if c["id"] == first["id"])
        assert item["service_provider"] == "Provider"
        assert item["service_date_text"] == "2026-12-30"
        repeat = _confirm(client, "service-owner", proposal.json()).json()
        assert repeat["service_summary"]["matched"] == 2
        assert len(client.get("/contracts", headers=headers).json()["items"]) == 5


def test_batch_imports_rentals_before_services_and_is_idempotent():
    with TestClient(app) as client:
        set_membership("service-batch")
        wb = Workbook()
        rent = wb.active
        rent.title = "Rental"
        rent.append(["Klient", "Lokalizacja", "Miasto", "Termin"])
        rent.append(["Tenant", "Street A", "Town", "2028-01-01"])
        service = _service(wb)
        service.append([None, 1, "Town", "street a", "3x2", "Provider", "  wiosna / 2027  "])
        guess = _upload(client, "service-batch", wb, [" PrZeKlEjKi ", "Rental"], batch=True)
        assert guess.status_code == 200, guess.text
        items = guess.json()["sheets"]
        mapping = [
            {"source_column_name": col, "target_field_name": target, "confirmed_by_user": True}
            for col, target in [("Klient", "advertiser_name"), ("Lokalizacja", "location_address"),
                                ("Miasto", "city"), ("Termin", "expiry_date")]
        ]
        request = {"sheets": [
            {"sheet_name": item["sheet_name"], "session_id": item["proposal"]["session_id"],
             "mapping": mapping if item["sheet_name"] == "Rental" else []}
            for item in items
        ]}
        for _ in range(2):
            response = client.post("/imports/confirm-mapping-batch", headers={"x-dev-user-id": "service-batch"}, json=request)
            assert response.status_code == 200, response.text
            assert response.json()["service_summary"]["matched"] == 1
        contracts = client.get("/contracts", headers={"x-dev-user-id": "service-batch"}).json()["items"]
        assert len(contracts) == 1
        assert contracts[0]["service_date_text"] == "  wiosna / 2027  "


def test_invalid_headers_never_imported_as_rentals_and_batch_rolls_back():
    with TestClient(app) as client:
        set_membership("service-invalid")
        wb = Workbook()
        wb.active.title = "Rental"
        wb.active.append(["Klient", "Lokalizacja"])
        wb.active.append(["Tenant", "Street"])
        ws = _service(wb)
        ws.cell(1, 6, "Unknown")
        ws.append([None, 1, "Town", "Street", "3x2", "Provider", "2027"])
        service = _upload(client, "service-invalid", wb, [" PrZeKlEjKi "]).json()
        result = _confirm(client, "service-invalid", service).json()
        assert result["service_summary"]["invalid"] == 1
        assert result["service_summary"]["issues"][0]["row"] is None
        assert client.get("/contracts", headers={"x-dev-user-id": "service-invalid"}).json()["items"] == []

        guess = _upload(client, "service-invalid", wb, ["Rental"], batch=True).json()["sheets"][0]
        request = {"sheets": [
            {"sheet_name": "Rental", "session_id": guess["proposal"]["session_id"],
             "mapping": [{"source_column_name": "Klient", "target_field_name": "advertiser_name"}]},
            {"sheet_name": "missing", "session_id": "not-found", "mapping": []},
        ]}
        response = client.post("/imports/confirm-mapping-batch", headers={"x-dev-user-id": "service-invalid"}, json=request)
        assert response.status_code == 400
        assert client.get("/contracts", headers={"x-dev-user-id": "service-invalid"}).json()["items"] == []


def test_legacy_provenance_and_existing_service_conflicts():
    with TestClient(app) as client:
        org = set_membership("service-legacy")
        legacy = _create(client, "service-legacy", "Legacy", contract_number="SYNTHETIC-1")
        target = _create(client, "service-legacy", "Real")
        engine = create_engine(f"sqlite:///{_db_path}")
        with Session(engine) as db:
            contract = db.get(Contract, legacy["id"])
            contract.source_file_name = "old.xlsx"
            contract.source_row_number = 2
            session = ImportSession(
                owner_user_id="service-legacy", organization_id=org,
                original_file_name="old.xlsx", file_type="xlsx", status=ImportStatus.completed,
            )
            db.add(session)
            db.flush()
            db.add(ImportRow(
                import_session_id=session.id, owner_user_id="service-legacy", organization_id=org,
                source_row_number=2, raw_payload={"__source_sheet": "Przeklejki "},
                contract_id=legacy["id"], status=ImportRowStatus.valid,
            ))
            db.commit()
        engine.dispose()
        patched = client.patch(
            f"/contracts/{target['id']}", headers={"x-dev-user-id": "service-legacy"},
            json={"service_provider": "Original", "service_date_text": None},
        )
        assert patched.json()["service_provider"] == "Original"
        wb = Workbook()
        wb.active.title = "Unused"
        ws = _service(wb)
        ws.append([None, 1, "Town", "Legacy", "3x2", "Provider", "date"])
        ws.append([None, 2, "Town", "Real", "3x2", "Different", "date"])
        proposal = _upload(client, "service-legacy", wb, [" PrZeKlEjKi "]).json()
        summary = _confirm(client, "service-legacy", proposal).json()["service_summary"]
        assert summary["unmatched"] == 1
        assert summary["conflicts"] == 1
        result = next(c for c in client.get("/contracts", headers={"x-dev-user-id": "service-legacy"}).json()["items"] if c["id"] == target["id"])
        assert result["service_provider"] == "Original"
        assert result["service_date_text"] is None

        # A real rental with a colliding key must not merge into the legacy service row.
        rental = Workbook()
        rental.active.append(["Numer", "Klient", "Lokalizacja", "Termin"])
        rental.active.append(["SYNTHETIC-1", "Tenant", "Legacy", "2028-01-01"])
        rental.active.title = "Rental"
        proposal = _upload(client, "service-legacy", rental, ["Rental"]).json()
        proposal["mapping_suggestions"] = [
            {"source_column_name": col, "target_field_name": target, "confirmed_by_user": True}
            for col, target in [("Numer", "contract_number"), ("Klient", "advertiser_name"),
                                ("Lokalizacja", "location_address"), ("Termin", "expiry_date")]
        ]
        assert _confirm(client, "service-legacy", proposal).status_code == 200
        summary = _confirm(client, "service-legacy", _upload(client, "service-legacy", wb, [" PrZeKlEjKi "]).json()).json()["service_summary"]
        assert summary["matched"] == 1
        assert len(client.get("/contracts", headers={"x-dev-user-id": "service-legacy"}).json()["items"]) == 3


def test_batch_rolls_back_after_second_sheet_failure(monkeypatch):
    async def fail_on_second(**kwargs):
        fail_on_second.calls += 1
        if fail_on_second.calls == 2:
            raise RuntimeError("synthetic failure")
    fail_on_second.calls = 0
    monkeypatch.setattr("app.services.import_processor.compute_active_columns_for_contracts", fail_on_second)
    with TestClient(app, raise_server_exceptions=False) as client:
        set_membership("service-atomic")
        wb = Workbook()
        for ws, name in [(wb.active, "Rental A"), (wb.create_sheet(), "Rental B")]:
            ws.title = name
            ws.append(["Klient", "Lokalizacja"])
            ws.append(["Tenant", name])
        guessed = _upload(client, "service-atomic", wb, ["Rental A", "Rental B"], batch=True).json()["sheets"]
        request = {"sheets": [
            {"sheet_name": item["sheet_name"], "session_id": item["proposal"]["session_id"],
             "mapping": [{"source_column_name": "Klient", "target_field_name": "advertiser_name"},
                         {"source_column_name": "Lokalizacja", "target_field_name": "location_address"}]}
            for item in guessed
        ]}
        response = client.post("/imports/confirm-mapping-batch", headers={"x-dev-user-id": "service-atomic"}, json=request)
        assert response.status_code == 500
        assert client.get("/contracts", headers={"x-dev-user-id": "service-atomic"}).json()["items"] == []


def test_service_fields_migration_round_trip(tmp_path):
    path = tmp_path / "migration.sqlite"
    cfg = migration_config(f"sqlite+aiosqlite:///{path}")
    command.upgrade(cfg, "head")
    engine = create_engine(f"sqlite:///{path}")
    assert {"service_provider", "service_date_text"} <= {c["name"] for c in inspect(engine).get_columns("contracts")}
    command.downgrade(cfg, "0003")
    assert not ({"service_provider", "service_date_text"} & {c["name"] for c in inspect(engine).get_columns("contracts")})
    engine.dispose()


@pytest.mark.parametrize("title", ["Przeklejki 2026", "Przeklejka", "Arkusz1"])
def test_service_header_with_unnamed_city_and_shifted_rows(title):
    wb = Workbook()
    ws = wb.active
    ws.title = title
    ws.append(["GRUPA", "l.p.", None, "lokalizacja", "powierzchnia",
               "Firma przeklejająca", "uwagi", "data planowanej  przeklejki"])
    ws.append([None, 1, "Town", "Street", "3x2", "Provider", None, None])
    ws.cell(36, 1, "Label")
    for row in (37, 38):
        for column, value in enumerate([row, "Town", "Street", "3x2", None, "Provider"], start=1):
            ws.cell(row, column, value)
    assert find_service_sheets(_bytes(wb), [title]) == {title}
    parsed = read_service_sheet(_bytes(wb), title, 0)
    assert parsed["error"] is None
    assert [(row["row"], row["invalid"]) for row in parsed["rows"]] == [
        (2, False), (37, True), (38, True),
    ]
    assert parsed["rows"][0]["city"] == "Town"
    assert parsed["rows"][0]["date"] is None


def test_service_blank_date_preserves_existing_value():
    with TestClient(app) as client:
        set_membership("service-blank-date")
        _create(client, "service-blank-date", "Street", service_date_text="koniec maja")
        wb = Workbook()
        wb.active.title = "Przeklejki"
        wb.active.append(["GRUPA", "l.p.", None, "lokalizacja", "powierzchnia",
                          "Firma przeklejająca", "uwagi", "data planowanej przeklejki"])
        wb.active.append([None, 1, "Town", "Street", "3x2", "Provider", None, None])
        proposal = _upload(client, "service-blank-date", wb, ["Przeklejki"]).json()
        assert _confirm(client, "service-blank-date", proposal).json()["service_summary"]["matched"] == 1
        contract = client.get("/contracts", headers={"x-dev-user-id": "service-blank-date"}).json()["items"][0]
        assert (contract["service_provider"], contract["service_date_text"]) == ("Provider", "koniec maja")


def test_rental_with_service_columns_and_blank_lessor_remains_rental():
    with TestClient(app) as client:
        user = "rental-service-columns"
        set_membership(user)
        wb = Workbook()
        wb.active.title = "Rental"
        wb.active.append(["lokalizacja", "wynajmujący", "Firma przeklejająca", "data planowanej przeklejki"])
        wb.active.append(["Street", None, "Provider", "maj"])
        proposal = _upload(client, user, wb, ["Rental"]).json()
        proposal["mapping_suggestions"] = [
            {"source_column_name": "lokalizacja", "target_field_name": "location_address",
             "confirmed_by_user": True}
        ]
        result = _confirm(client, user, proposal)
        assert result.status_code == 200
        assert result.json()["service_summary"] is None
        assert len(client.get("/contracts", headers={"x-dev-user-id": user}).json()["items"]) == 1


def test_city_and_surface_disambiguate_only_when_other_candidates_conflict():
    with TestClient(app) as client:
        user = "service-location"
        set_membership(user)
        first = _create(client, user, "Street", city="Town", surface_size="3x2")
        _create(client, user, "Street", city="Elsewhere", surface_size="3x2")
        _create(client, user, "Street", city="Town", surface_size="6x3")
        wb = Workbook()
        wb.active.title = "Unused"
        _service(wb).append([None, 1, "Town", "Street", "3x2", "Provider", "2027"])
        proposal = _upload(client, user, wb, [" PrZeKlEjKi "]).json()
        assert _confirm(client, user, proposal).json()["service_summary"]["matched"] == 1
        items = client.get("/contracts", headers={"x-dev-user-id": user}).json()["items"]
        assert [item["id"] for item in items if item["service_provider"] == "Provider"] == [first["id"]]


def test_legacy_same_file_and_row_does_not_prove_contract_origin():
    with TestClient(app) as client:
        user = "service-uncertain"
        org = set_membership(user)
        contract = _create(client, user, "Street", contract_number="SYN-9")
        engine = create_engine(f"sqlite:///{_db_path}")
        with Session(engine) as db:
            saved = db.get(Contract, contract["id"])
            saved.source_file_name = "synthetic.xlsx"
            saved.source_row_number = 1
            for sheet in ("Rental", "Przeklejki "):
                session = ImportSession(
                    owner_user_id=user, organization_id=org, original_file_name="synthetic.xlsx",
                    file_type="xlsx", status=ImportStatus.completed,
                )
                db.add(session)
                db.flush()
                db.add(ImportRow(
                    import_session_id=session.id, owner_user_id=user, organization_id=org,
                    source_row_number=1, raw_payload={"__source_sheet": sheet},
                    status=ImportRowStatus.valid,
                ))
            db.commit()
        engine.dispose()
        wb = Workbook()
        wb.active.title = "Unused"
        _service(wb).append([None, 1, "Town", "Street", "3x2", "Provider", "2027"])
        proposal = _upload(client, user, wb, [" PrZeKlEjKi "]).json()
        result = _confirm(client, user, proposal).json()
        assert result["service_summary"]["ambiguous"] == 1
        assert result["ambiguous_rows"] == 0
        assert client.get("/contracts", headers={"x-dev-user-id": user}).json()["items"][0]["service_provider"] is None


def test_repeat_import_without_business_key_uses_linked_identical_source_row():
    with TestClient(app) as client:
        user = "service-no-key"
        set_membership(user)
        wb = Workbook()
        wb.active.title = "Rental"
        wb.active.append(["Uwagi"])
        wb.active.append(["Opis"])

        def proposal():
            value = _upload(client, user, wb, ["Rental"]).json()
            value["mapping_suggestions"] = [
                {"source_column_name": "Uwagi", "target_field_name": "notes", "confirmed_by_user": True}
            ]
            return value

        first = proposal()
        assert _confirm(client, user, first).status_code == 200
        assert _confirm(client, user, first).status_code == 200
        assert _confirm(client, user, proposal()).status_code == 200
        assert len(client.get("/contracts", headers={"x-dev-user-id": user}).json()["items"]) == 1
        wb.active.cell(2, 1, "Inny opis")
        assert _confirm(client, user, proposal()).status_code == 200
        assert len(client.get("/contracts", headers={"x-dev-user-id": user}).json()["items"]) == 2


def test_single_session_mixed_sheets_imports_rental_first():
    with TestClient(app) as client:
        set_membership("service-mixed")
        wb = Workbook()
        wb.active.title = "Rental"
        wb.active.append(["Klient", "Lokalizacja", "Termin"])
        wb.active.append(["Tenant", "Street", "2028-01-01"])
        _service(wb).append([None, 1, "Town", "Street", "3x2", "Provider", "NA"])
        proposal = _upload(client, "service-mixed", wb, [" PrZeKlEjKi ", "Rental"]).json()
        proposal["mapping_suggestions"] = [
            {"source_column_name": col, "target_field_name": target, "confirmed_by_user": True}
            for col, target in [("Klient", "advertiser_name"), ("Lokalizacja", "location_address"),
                                ("Termin", "expiry_date")]
        ]
        result = _confirm(client, "service-mixed", proposal)
        assert result.status_code == 200, result.text
        assert result.json()["service_summary"]["matched"] == 1
        contracts = client.get("/contracts", headers={"x-dev-user-id": "service-mixed"}).json()["items"]
        assert len(contracts) == 1
        assert contracts[0]["service_date_text"] == "NA"


def test_old_service_session_is_rejected_without_erasing_provenance():
    with TestClient(app) as client:
        org = set_membership("service-old-session")
        engine = create_engine(f"sqlite:///{_db_path}")
        with Session(engine) as db:
            session = ImportSession(
                owner_user_id="service-old-session", organization_id=org,
                original_file_name="old.xlsx", file_type="xlsx", status=ImportStatus.mapped,
                storage_path=json.dumps({"all_rows": [{"__source_sheet": "Przeklejki ", "A": "value"}]}),
            )
            db.add(session)
            db.flush()
            session_id = session.id
            db.add(ImportRow(
                import_session_id=session_id, owner_user_id="service-old-session", organization_id=org,
                source_row_number=1, raw_payload={"__source_sheet": "Przeklejki "},
            ))
            db.commit()
        response = client.post(
            "/imports/confirm-mapping", headers={"x-dev-user-id": "service-old-session"},
            json={"session_id": session_id, "mapping": []},
        )
        assert response.status_code == 400
        with Session(engine) as db:
            assert db.query(ImportRow).filter_by(import_session_id=session_id).count() == 1
        engine.dispose()


def test_disagreeing_service_rows_do_not_pick_a_winner():
    with TestClient(app) as client:
        set_membership("service-disagreement")
        _create(client, "service-disagreement", "Street")
        wb = Workbook()
        wb.active.title = "Unused"
        ws = _service(wb)
        ws.append([None, 1, "Town", "Street", "3x2", "First", "2027"])
        ws.append([None, 2, "Town", "Street", "3x2", "Second", "2028"])
        proposal = _upload(client, "service-disagreement", wb, [" PrZeKlEjKi "]).json()
        summary = _confirm(client, "service-disagreement", proposal).json()["service_summary"]
        assert summary["matched"] == 0
        assert summary["conflicts"] == 2
        contract = client.get("/contracts", headers={"x-dev-user-id": "service-disagreement"}).json()["items"][0]
        assert contract["service_provider"] is None
        assert contract["service_date_text"] is None


def test_batch_disagreement_across_sessions_does_not_pick_a_winner():
    with TestClient(app) as client:
        set_membership("service-batch-disagreement")
        _create(client, "service-batch-disagreement", "Street")
        requests = []
        for provider in ("First", "Second"):
            wb = Workbook()
            wb.active.title = "Unused"
            _service(wb).append([None, 1, "Town", "Street", "3x2", provider, "2027"])
            proposal = _upload(client, "service-batch-disagreement", wb, [" PrZeKlEjKi "]).json()
            requests.append({"sheet_name": " PrZeKlEjKi ", "session_id": proposal["session_id"], "mapping": []})
        response = client.post(
            "/imports/confirm-mapping-batch", headers={"x-dev-user-id": "service-batch-disagreement"},
            json={"sheets": requests},
        )
        assert response.status_code == 200
        assert response.json()["service_summary"]["conflicts"] == 2
        contract = client.get("/contracts", headers={"x-dev-user-id": "service-batch-disagreement"}).json()["items"][0]
        assert contract["service_provider"] is None
