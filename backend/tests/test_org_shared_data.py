"""PR2: tenant data is shared per organization (organization_id), with role-based write access."""

from __future__ import annotations

import argparse
import asyncio
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.main import app
from app.models import Organization, OrganizationInvite, OrganizationMember, OrgRole, Profile
from scripts import add_org_member
from tests.conftest import _db_path, set_membership

_BACKEND = Path(__file__).resolve().parents[1]


def _headers(user_id: str, email: str | None = None) -> dict[str, str]:
    return {"x-dev-user-id": user_id, "x-dev-user-email": email or f"{user_id}@billboardhub.test"}


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@pytest.fixture
def client() -> TestClient:
    with TestClient(app) as test_client:  # startup creates the schema
        yield test_client


@pytest.fixture
def team() -> dict[str, dict[str, str]]:
    """One organization with an admin, a member and a viewer, plus an outsider in another org."""
    ids = {role: _unique(role) for role in ("admin", "member", "viewer", "outsider")}
    org_id = set_membership(ids["admin"], role="admin")
    set_membership(ids["member"], role="member", organization_id=org_id)
    set_membership(ids["viewer"], role="viewer", organization_id=org_id)
    set_membership(ids["outsider"], role="admin")
    return {role: _headers(user_id) for role, user_id in ids.items()}


def _create_contract(client: TestClient, headers: dict[str, str], **body: object) -> dict:
    payload = {"advertiser_name": "Klient", "expiry_unknown": True, **body}
    response = client.post("/contracts", headers=headers, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _contracts(client: TestClient, headers: dict[str, str]) -> list[dict]:
    response = client.get("/contracts", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _run_import(
    client: TestClient, headers: dict[str, str], csv: str, *, filename: str = "portfel.csv", extra: dict | None = None
) -> dict:
    guess = client.post(
        "/imports/guess-mapping",
        headers=headers,
        files={"file": (filename, csv.encode("utf-8"), "text/csv")},
        data={"header_row_1based": "0"},
    )
    assert guess.status_code == 200, guess.text
    proposal = guess.json()
    payload = {
        "session_id": proposal["session_id"],
        "mapping": [
            {
                "source_column_name": m["source_column_name"],
                "target_field_name": m["target_field_name"],
                "confirmed_by_user": True,
                "user_override": True,
                "transform_hint": m.get("transform_hint"),
            }
            for m in proposal["mapping_suggestions"]
        ],
        **(extra or {}),
    }
    confirm = client.post("/imports/confirm-mapping", headers=headers, json=payload)
    assert confirm.status_code == 200, confirm.text
    return confirm.json()


# --- sharing and isolation -------------------------------------------------------------------


def test_members_of_one_organization_share_contracts(client: TestClient, team: dict) -> None:
    created = _create_contract(client, team["admin"], advertiser_name="Wspólny klient")

    for role in ("member", "viewer"):
        assert [item["id"] for item in _contracts(client, team[role])] == [created["id"]]

    patched = client.patch(f"/contracts/{created['id']}", headers=team["member"], json={"city": "Ełk"})
    assert patched.status_code == 200, patched.text
    assert _contracts(client, team["admin"])[0]["city"] == "Ełk"


def test_other_organization_cannot_see_or_touch_contracts(client: TestClient, team: dict) -> None:
    created = _create_contract(client, team["member"])

    assert _contracts(client, team["outsider"]) == []
    assert client.patch(f"/contracts/{created['id']}", headers=team["outsider"], json={"city": "X"}).status_code == 404
    assert client.delete(f"/contracts/{created['id']}", headers=team["outsider"]).status_code == 404
    assert [item["id"] for item in _contracts(client, team["member"])] == [created["id"]]


def test_client_sent_tenant_fields_are_ignored(client: TestClient, team: dict) -> None:
    outsider_org = client.get("/org/me", headers=team["outsider"]).json()["organization"]["id"]
    _create_contract(
        client,
        team["member"],
        advertiser_name="Podrzucony",
        owner_user_id="victim-user",
        organization_id=outsider_org,
    )
    assert _contracts(client, team["outsider"]) == []
    assert [item["advertiser_name"] for item in _contracts(client, team["member"])] == ["Podrzucony"]

    result = _run_import(
        client,
        team["member"],
        "Najemca,Miasto,Adres,Data_wygasniecia\nKlient Importu,Ełk,Ogrodowa 1,2027-01-31\n",
        extra={"owner_user_id": "victim-user", "organization_id": outsider_org},
    )
    assert result["imported_rows"] == 1
    assert _contracts(client, team["outsider"]) == []
    assert len(_contracts(client, team["admin"])) == 2

    column = client.post(
        "/contracts/custom-columns",
        headers=team["outsider"],
        json={"owner_user_id": "victim-user", "name": "Ocena", "prompt_template": "Oceń", "output_type": "text"},
    )
    assert column.status_code == 200, column.text
    assert client.get("/contracts/custom-columns", headers=team["admin"]).json()["items"] == []
    outsider_columns = client.get("/contracts/custom-columns", headers=team["outsider"]).json()["items"]
    assert [item["name"] for item in outsider_columns] == ["Ocena"]


# --- roles -----------------------------------------------------------------------------------


def test_viewer_is_read_only(client: TestClient, team: dict) -> None:
    created = _create_contract(client, team["member"])
    viewer = team["viewer"]

    assert client.get("/contracts", headers=viewer).status_code == 200
    assert client.get("/contracts/custom-columns", headers=viewer).status_code == 200
    assert client.get("/imports/templates", headers=viewer).status_code == 200

    csv_file = {"file": ("x.csv", b"Najemca\nA\n", "text/csv")}
    writes = [
        client.post("/contracts", headers=viewer, json={"advertiser_name": "X", "expiry_unknown": True}),
        client.patch(f"/contracts/{created['id']}", headers=viewer, json={"city": "X"}),
        client.delete(f"/contracts/{created['id']}", headers=viewer),
        client.delete("/contracts", headers=viewer),
        client.post(
            f"/contracts/{created['id']}/photo",
            headers=viewer,
            files={"photo": ("p.png", b"\x89PNG", "image/png")},
            data={"width": "1", "height": "1"},
        ),
        client.delete(f"/contracts/{created['id']}/photo", headers=viewer),
        client.post(
            "/contracts/custom-columns",
            headers=viewer,
            json={"name": "X", "prompt_template": "Y", "output_type": "text"},
        ),
        client.post("/imports/inspect", headers=viewer, files=csv_file),
        client.post("/imports/guess-mapping", headers=viewer, files=csv_file),
        client.post("/imports/guess-mapping-batch", headers=viewer, files=csv_file),
        client.post("/imports/confirm-mapping", headers=viewer, json={"session_id": "x", "mapping": []}),
        client.post("/imports/confirm-mapping-batch", headers=viewer, json={"sheets": []}),
    ]
    for response in writes:
        assert response.status_code == 403, (response.request.method, response.request.url, response.text)
        assert response.json()["detail"].startswith("read_only")
    assert [item["id"] for item in _contracts(client, team["admin"])] == [created["id"]]


def test_delete_all_is_admin_only_and_scoped_to_the_organization(client: TestClient, team: dict) -> None:
    _create_contract(client, team["member"])
    _create_contract(client, team["admin"])
    _create_contract(client, team["outsider"])

    forbidden = client.delete("/contracts", headers=team["member"])
    assert forbidden.status_code == 403
    assert forbidden.json()["detail"].startswith("insufficient_role")
    assert len(_contracts(client, team["admin"])) == 2

    assert client.delete("/contracts", headers=team["admin"]).status_code == 204
    assert _contracts(client, team["member"]) == []
    assert len(_contracts(client, team["outsider"])) == 1


def test_hubert_is_available_to_viewers_with_org_context_and_private_conversations(
    client: TestClient, team: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_contract(client, team["member"], advertiser_name="Kontekst Organizacji")
    prompts: list[str] = []

    def fake_chat(*, use_case: str, system_prompt: str, user_prompt: str, temperature: float):
        prompts.append(user_prompt)
        return {"response": "ok"}, "fake-model"

    monkeypatch.setattr("app.services.hubert.chat_json_with_fallback", fake_chat)

    asked = client.post("/hubert/ask", headers=team["viewer"], json={"message": "Ile mam umów?"})
    assert asked.status_code == 200, asked.text
    assert "Kontekst Organizacji" in prompts[-1]
    conversation_id = asked.json()["conversation_id"]

    again = client.post(
        "/hubert/ask", headers=team["viewer"], json={"message": "A teraz?", "conversation_id": conversation_id}
    )
    assert again.status_code == 200, again.text

    for intruder in ("member", "outsider"):
        hijack = client.post(
            "/hubert/ask", headers=team[intruder], json={"message": "Hej", "conversation_id": conversation_id}
        )
        assert hijack.status_code == 404, hijack.text

    client.post("/hubert/ask", headers=team["outsider"], json={"message": "Moje umowy?"})
    assert "Kontekst Organizacji" not in prompts[-1]


# --- membership: none / invite ---------------------------------------------------------------


def test_user_without_membership_gets_clear_403(client: TestClient) -> None:
    headers = _headers(_unique("nobody"))
    for response in (
        client.get("/contracts", headers=headers),
        client.post("/contracts", headers=headers, json={"advertiser_name": "X", "expiry_unknown": True}),
        client.post("/hubert/ask", headers=headers, json={"message": "Hej"}),
    ):
        assert response.status_code == 403
        assert response.json()["detail"].startswith("not_a_member")
    assert client.get("/org/me", headers=headers).status_code == 404


def _add_invite(org_id: str, email: str, *, role: OrgRole, expires_in: timedelta, accepted: bool = False) -> str:
    with Session(create_engine(f"sqlite:///{_db_path}")) as session:
        invite = OrganizationInvite(
            organization_id=org_id,
            email=email,
            role=role,
            token_hash=uuid.uuid4().hex,
            expires_at=datetime.now(UTC) + expires_in,
            accepted_at=datetime.now(UTC) if accepted else None,
            created_by_user_id="test",
        )
        session.add(invite)
        session.commit()
        return invite.id


def _invite_accepted_at(invite_id: str) -> datetime | None:
    with Session(create_engine(f"sqlite:///{_db_path}")) as session:
        return session.get(OrganizationInvite, invite_id).accepted_at


def test_valid_invite_is_accepted_automatically_case_insensitive(client: TestClient, team: dict) -> None:
    org_id = client.get("/org/me", headers=team["admin"]).json()["organization"]["id"]
    _create_contract(client, team["admin"], advertiser_name="Dla nowej osoby")
    email = f"{_unique('nowa')}@firma.pl"
    invite_id = _add_invite(org_id, email.upper(), role=OrgRole.viewer, expires_in=timedelta(days=3))
    headers = _headers(_unique("invitee"), email)

    listed = client.get("/contracts", headers=headers)
    assert listed.status_code == 200, listed.text
    assert [item["advertiser_name"] for item in listed.json()["items"]] == ["Dla nowej osoby"]
    me = client.get("/org/me", headers=headers).json()
    assert (me["organization"]["id"], me["role"]) == (org_id, "viewer")
    assert _invite_accepted_at(invite_id) is not None
    # Invite role is enforced.
    assert client.post("/contracts", headers=headers, json={"advertiser_name": "X", "expiry_unknown": True}).status_code == 403


def test_expired_or_already_accepted_invites_are_ignored(client: TestClient, team: dict) -> None:
    org_id = client.get("/org/me", headers=team["admin"]).json()["organization"]["id"]
    expired_email = f"{_unique('expired')}@firma.pl"
    used_email = f"{_unique('used')}@firma.pl"
    expired_id = _add_invite(org_id, expired_email, role=OrgRole.member, expires_in=timedelta(days=-1))
    _add_invite(org_id, used_email, role=OrgRole.member, expires_in=timedelta(days=3), accepted=True)

    for email in (expired_email, used_email):
        response = client.get("/contracts", headers=_headers(_unique("late"), email))
        assert response.status_code == 403
        assert response.json()["detail"].startswith("not_a_member")
    assert _invite_accepted_at(expired_id) is None


# --- import safety ---------------------------------------------------------------------------


def test_import_by_one_member_never_deletes_colleagues_contracts(client: TestClient, team: dict) -> None:
    manual = _create_contract(client, team["admin"], advertiser_name="Ręczna umowa admina")
    first = _run_import(
        client, team["admin"], "Najemca,Miasto,Adres,Data_wygasniecia\nKlient Admina,Ełk,Lipowa 1,2027-01-31\n"
    )
    assert first["imported_rows"] == 1

    second = _run_import(
        client,
        team["member"],
        "Najemca,Miasto,Adres,Data_wygasniecia\nKlient Członka,Ełk,Polna 2,2027-03-31\n",
        filename="inny.csv",
    )
    assert second["imported_rows"] == 1

    names = sorted(item["advertiser_name"] for item in _contracts(client, team["viewer"]))
    assert names == ["Klient Admina", "Klient Członka", "Ręczna umowa admina"]
    assert manual["id"] in {item["id"] for item in _contracts(client, team["member"])}


def test_reimport_keeps_existing_values_when_cells_are_empty(client: TestClient, team: dict) -> None:
    header = "Nr_umowy,Najemca,Miasto,Adres,Data_wygasniecia,Telefon osoby kontaktowej,Uwagi\n"
    _run_import(client, team["member"], header + "ELK-77,Klient Pełny,Ełk,Lipowa 1,2027-01-31,600100200,Ważna uwaga\n")
    before = _contracts(client, team["member"])
    assert len(before) == 1
    assert before[0]["contact_phone"] == "600100200"
    assert before[0]["notes"] == "Ważna uwaga"

    result = _run_import(client, team["admin"], header + "ELK-77,Klient Pełny,Ełk,Lipowa 1,,,\n")
    assert result["imported_rows"] == 1

    after = _contracts(client, team["member"])
    assert [item["id"] for item in after] == [before[0]["id"]]
    assert after[0]["contact_phone"] == "600100200"
    assert after[0]["notes"] == "Ważna uwaga"
    assert after[0]["expiry_date"] == "2027-01-31"
    assert after[0]["expiry_unknown"] is False


def test_ambiguous_match_skips_row_and_reports_it(client: TestClient, team: dict) -> None:
    first = _create_contract(client, team["admin"], advertiser_name="Pierwszy", contract_number="DUP-1")
    second = _create_contract(client, team["member"], advertiser_name="Drugi", contract_number="DUP-1")

    result = _run_import(
        client, team["member"], "Nr_umowy,Najemca,Data_wygasniecia\nDUP-1,Nadpisanie,2028-01-31\n"
    )
    assert result["ambiguous_rows"] == 1
    assert result["imported_rows"] == 0
    assert result["invalid_rows"] == 1
    assert "2 istniejących umów" in result["errors_preview"][0]["errors"][0]["reason"]

    items = {item["id"]: item["advertiser_name"] for item in _contracts(client, team["admin"])}
    assert items == {first["id"]: "Pierwszy", second["id"]: "Drugi"}


def test_reimport_of_same_file_with_duplicate_keys_matches_by_source_row(client: TestClient, team: dict) -> None:
    csv = (
        "Nr_umowy,Najemca,Miasto,Adres,Data_wygasniecia\n"
        "TWIN,Klient 1,Ełk,Lipowa 1,2027-01-31\n"
        "TWIN,Klient 2,Ełk,Lipowa 2,2027-02-28\n"
    )
    first = _run_import(client, team["member"], csv, filename="twins.csv")
    assert first["imported_rows"] == 2
    ids_before = {item["advertiser_name"]: item["id"] for item in _contracts(client, team["member"])}

    again = _run_import(client, team["member"], csv, filename="twins.csv")
    assert again["imported_rows"] == 2
    assert again["ambiguous_rows"] == 0
    ids_after = {item["advertiser_name"]: item["id"] for item in _contracts(client, team["member"])}
    assert ids_after == ids_before


# --- scripts / migrations --------------------------------------------------------------------


def _script_db(tmp_path: Path) -> tuple[str, Path]:
    path = tmp_path / "members.sqlite"
    engine = create_engine(f"sqlite:///{path}")
    from app.models import Base

    Base.metadata.create_all(engine)
    now = datetime(2026, 1, 1)
    with Session(engine) as session:
        session.add_all(
            [
                Organization(id="org-a", name="Firma A"),
                Organization(id="org-b", name="Firma B"),
                Profile(user_id="u-existing", email="Jan@Firma.pl", created_at=now, updated_at=now),
                Profile(user_id="u-elsewhere", email="ela@firma.pl", created_at=now, updated_at=now),
                OrganizationMember(organization_id="org-b", user_id="u-elsewhere", role=OrgRole.member),
            ]
        )
        session.commit()
    engine.dispose()
    return f"sqlite+aiosqlite:///{path}", path


def _rows(path: Path, sql: str) -> list[tuple]:
    with sqlite3.connect(path) as conn:
        return conn.execute(sql).fetchall()


def test_add_org_member_script_dry_run_then_apply(tmp_path: Path) -> None:
    url, path = _script_db(tmp_path)

    dry = asyncio.run(add_org_member.run_add_member(url, email="jan@firma.pl", org_name="firma a"))
    assert not dry.errors and not dry.applied
    assert _rows(path, "SELECT user_id FROM organization_members WHERE organization_id = 'org-a'") == []

    applied = asyncio.run(
        add_org_member.run_add_member(url, email="JAN@firma.pl", org_id="org-a", role=OrgRole.viewer, apply=True)
    )
    assert applied.applied and not applied.errors
    assert _rows(path, "SELECT user_id, role FROM organization_members WHERE organization_id = 'org-a'") == [
        ("u-existing", "viewer")
    ]

    invited = asyncio.run(add_org_member.run_add_member(url, email="Nowy@Firma.pl", org_id="org-a", apply=True))
    assert invited.applied
    assert _rows(path, "SELECT email, role, accepted_at FROM organization_invites") == [("nowy@firma.pl", "member", None)]
    refreshed = asyncio.run(
        add_org_member.run_add_member(url, email="nowy@firma.pl", org_id="org-a", role=OrgRole.admin, apply=True)
    )
    assert refreshed.applied
    assert _rows(path, "SELECT email, role FROM organization_invites") == [("nowy@firma.pl", "admin")]

    elsewhere = asyncio.run(add_org_member.run_add_member(url, email="ela@firma.pl", org_id="org-a", apply=True))
    assert elsewhere.errors and not elsewhere.applied
    missing = asyncio.run(add_org_member.run_add_member(url, email="x@firma.pl", org_name="Brak"))
    assert missing.errors


def _alembic(url: str, *args: str) -> None:
    cfg = Config(str(_BACKEND / "alembic.ini"))
    cfg.cmd_opts = argparse.Namespace(x=[f"dburl={url}"])
    getattr(command, args[0])(cfg, *args[1:])


_INSERT_CONTRACT = (
    "INSERT INTO contracts (id, owner_user_id, advertiser_name, billboard_type, contract_status, expiry_date, "
    "currency, created_at, updated_at) VALUES ('{contract_id}', 'u1', 'A', 'other', 'draft', '2030-01-01', "
    "'PLN', '2026-01-01', '2026-01-01')"
)


def test_migration_0003_requires_backfill_then_enforces_not_null(tmp_path: Path) -> None:
    path = tmp_path / "migrate.sqlite"
    url = f"sqlite+aiosqlite:///{path}"
    _alembic(url, "upgrade", "0002")
    with sqlite3.connect(path) as conn:
        conn.execute(
            _INSERT_CONTRACT.format(contract_id="c1")
        )

    with pytest.raises(RuntimeError, match=r"contracts=1.*backfill_organizations --apply"):
        _alembic(url, "upgrade", "0003")
    assert _rows(path, "SELECT version_num FROM alembic_version") == [("0002",)]

    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO organizations (id, name, created_at) VALUES ('o1', 'Org', '2026-01-01')")
        conn.execute("UPDATE contracts SET organization_id = 'o1'")
    _alembic(url, "upgrade", "0003")
    assert _rows(path, "SELECT version_num FROM alembic_version") == [("0003",)]
    with sqlite3.connect(path) as conn:
        not_null = {row[1]: row[3] for row in conn.execute("PRAGMA table_info(contracts)")}
        assert not_null["organization_id"] == 1
        assert ("organizations", "organization_id", "id") in {
            (row[2], row[3], row[4]) for row in conn.execute("PRAGMA foreign_key_list(contracts)")
        }
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                _INSERT_CONTRACT.format(contract_id="c2")
            )

    _alembic(url, "downgrade", "0002")
    with sqlite3.connect(path) as conn:
        not_null = {row[1]: row[3] for row in conn.execute("PRAGMA table_info(contracts)")}
    assert not_null["organization_id"] == 0
