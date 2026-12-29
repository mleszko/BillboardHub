from io import BytesIO

from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.api.routes.imports import _normalize_sheet_names
from app.main import app
from tests.conftest import set_membership


def test_normalize_sheet_names_preserves_significant_whitespace() -> None:
    assert _normalize_sheet_names("Przeklejki ", ["Przeklejki "]) == ["Przeklejki "]
    assert _normalize_sheet_names(" ", [" ", "Arkusz A"]) == ["Arkusz A"]


def test_guess_mapping_batch_accepts_sheet_name_with_trailing_space() -> None:
    workbook = Workbook()
    workbook.active.title = "Arkusz A"
    workbook.active.append(["Miasto", "Adres"])
    workbook.active.append(["Suwałki", "Adres 1"])
    trailing_space_sheet = workbook.create_sheet("Przeklejki ")
    trailing_space_sheet.append(["Miasto", "Adres"])
    trailing_space_sheet.append(["Białystok", "Adres 2"])
    file_buffer = BytesIO()
    workbook.save(file_buffer)

    with TestClient(app) as client:
        set_membership("sheet-name-user")
        response = client.post(
            "/imports/guess-mapping-batch",
            headers={"x-dev-user-id": "sheet-name-user"},
            files={
                "file": (
                    "sheets.xlsx",
                    file_buffer.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            data={"sheet_names": ["Arkusz A", "Przeklejki "], "header_row_1based": "1"},
        )

    assert response.status_code == 200, response.text
    assert [sheet["sheet_name"] for sheet in response.json()["sheets"]] == [
        "Arkusz A",
        "Przeklejki ",
    ]


def test_import_inspect_registered_in_openapi() -> None:
    client = TestClient(app)
    response = client.get("/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/imports/inspect" in paths
    assert "post" in paths["/imports/inspect"]


def test_api_prefixed_import_inspect_route_exists() -> None:
    """Mirrored under /api for proxies; omitted from OpenAPI to avoid duplicates."""
    client = TestClient(app)
    response = client.post("/api/imports/inspect")
    assert response.status_code != 404
