import asyncio
import fcntl
import logging
import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

from alembic import command
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.main import app
from app.models import Contract
from app.services import geocoding
from app.services.import_processor import _merge_into_existing_contract
from tests.conftest import _db_path, migration_config, set_membership
from tests.test_import_dedupe import _run_import


@pytest.fixture
def context(monkeypatch):
    user, outsider, viewer = (str(uuid4()) for _ in range(3))
    org = set_membership(user)
    set_membership(outsider)
    set_membership(viewer, role="viewer", organization_id=org)
    headers = lambda uid: {"x-dev-user-id": uid, "x-dev-user-email": f"{uid}@test.local"}  # noqa: E731
    monkeypatch.setattr(geocoding, "get_settings", lambda: SimpleNamespace(
        geocoding_endpoint="https://geocoder.invalid/search", geocoding_user_agent="TestApp/1 test@example.invalid"
    ))
    original = httpx.AsyncClient
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json=[
            {"lat": "52.1", "lon": "21.2", "display_name": "First"},
            {"lat": "52.2", "lon": "21.3", "display_name": "Second"},
        ])

    def client_factory(**kwargs):
        return original(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(geocoding.httpx, "AsyncClient", client_factory)
    engine = create_engine(f"sqlite:///{_db_path}")
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM geocode_rate"))
        conn.execute(text("DELETE FROM geocode_cache"))
    engine.dispose()
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, writer=headers(user), outsider=headers(outsider),
                              viewer=headers(viewer), calls=calls, async_client=original)


def create(ctx, **kwargs):
    response = ctx.client.post("/contracts", headers=ctx.writer, json={
        "advertiser_name": "SECRET CLIENT", "city": "Example City",
        "location_address": "Main Street 1", **kwargs,
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def search(ctx, cid, body=None, headers=None):
    return ctx.client.post(f"/contracts/{cid}/geocode", headers=headers or ctx.writer,
                           json={"consent": True} if body is None else body)


def confirm(ctx, cid, **changes):
    return ctx.client.post(f"/contracts/{cid}/geocode/confirm", headers=ctx.writer, json={
        "city": "Example City", "address": "Main Street 1", "latitude": 52.1, "longitude": 21.2,
        **changes,
    })


def reset_rate():
    engine = create_engine(f"sqlite:///{_db_path}")
    with engine.begin() as conn:
        conn.execute(text("UPDATE geocode_rate SET last_request=0"))
    engine.dispose()


def read_contract(cid):
    engine = create_engine(f"sqlite:///{_db_path}")
    with Session(engine) as session:
        contract = session.get(Contract, cid)
        session.expunge(contract)
    engine.dispose()
    return contract


def hold_sqlite_lock(started, release):
    with open(str(_db_path.resolve()) + ".geocode.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        started.set()
        release.wait(10)


def test_consent_tenant_cache_rate_and_privacy(context):
    ctx = context
    cid = create(ctx)
    path = f"/contracts/{cid}/geocode"
    assert ctx.client.post(path, json={"consent": True}).status_code == 401
    assert search(ctx, cid, headers=ctx.viewer).status_code == 403
    assert search(ctx, cid, headers=ctx.outsider).status_code == 404
    for body in ({}, {"consent": False}, {"consent": 1}, {"consent": "true"}, {"consent": True, "extra": 1}):
        assert search(ctx, cid, body).status_code == 422
    assert not ctx.calls
    response = search(ctx, cid)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "city": "Example City", "address": "Main Street 1",
        "candidates": [
            {"latitude": 52.1, "longitude": 21.2, "label": "First"},
            {"latitude": 52.2, "longitude": 21.3, "label": "Second"},
        ],
    }
    request = ctx.calls[0]
    assert dict(request.url.params) == {"street": "Main Street 1", "city": "Example City", "format": "jsonv2", "limit": "5"}
    assert "SECRET" not in str(request.url)
    assert request.headers["user-agent"] == "TestApp/1 test@example.invalid"
    assert search(ctx, cid).json() == response.json()
    assert len(ctx.calls) == 1
    other = create(ctx, location_address="Another Street")
    assert search(ctx, other).status_code == 429
    foreign = ctx.client.post("/contracts", headers=ctx.outsider, json={
        "advertiser_name": "Other", "city": "Example City", "location_address": "Main Street 1",
    })
    assert foreign.status_code == 201
    assert search(ctx, foreign.json()["id"], headers=ctx.outsider).status_code == 429
    assert len(ctx.calls) == 1
    reset_rate()
    assert search(ctx, other).status_code == 200
    assert len(ctx.calls) == 2


def test_sqlite_rate_lock_is_shared_across_processes(context):
    ctx = context
    cid = create(ctx)
    process_context = multiprocessing.get_context("spawn")
    started, release = process_context.Event(), process_context.Event()
    process = process_context.Process(target=hold_sqlite_lock, args=(started, release))
    process.start()
    try:
        assert started.wait(10)
        assert search(ctx, cid).status_code == 429
        assert not ctx.calls
    finally:
        release.set()
        process.join(10)
    assert process.exitcode == 0


def test_confirm_validation_stale_and_existing_coordinates(context):
    ctx = context
    cid = create(ctx)
    for changes in ({"latitude": "52"}, {"latitude": True}, {"latitude": 91}, {"longitude": -181}):
        assert confirm(ctx, cid, **changes).status_code == 422
    assert confirm(ctx, cid, city="Old city").status_code == 409
    assert ctx.client.post(f"/contracts/{cid}/geocode/confirm", headers=ctx.outsider, json={
        "city": "Example City", "address": "Main Street 1", "latitude": 1, "longitude": 2,
    }).status_code == 404
    assert confirm(ctx, cid).status_code == 200
    saved = read_contract(cid)
    assert saved.geocode_provider == "nominatim"
    assert saved.geocode_city == "Example City" and saved.geocode_address == "Main Street 1"
    assert saved.geocode_confirmed_by == ctx.writer["x-dev-user-id"] and saved.geocode_confirmed_at
    assert confirm(ctx, cid, latitude=20).status_code == 409
    assert search(ctx, cid).status_code == 409
    for gps in ({"gps_coordinates_raw": "+52.1, +21.2"}, {"latitude": 52}, {"gps_coordinates_raw": "https://maps.google.com/?q=52,21"}):
        existing = create(ctx, **gps)
        assert search(ctx, existing).status_code == 409
        assert confirm(ctx, existing).status_code == 409
    missing = create(ctx, city="  ")
    assert search(ctx, missing).status_code == 422
    assert not ctx.calls


def test_patch_and_import_invalidate_geocodes_not_manual(context):
    ctx = context
    cid = create(ctx)
    assert confirm(ctx, cid).status_code == 200
    changed = ctx.client.patch(f"/contracts/{cid}", headers=ctx.writer, json={"city": "New City"})
    assert changed.status_code == 200
    assert changed.json()["latitude"] is None and changed.json()["longitude"] is None
    assert read_contract(cid).geocode_provider is None
    cid = create(ctx)
    assert confirm(ctx, cid).status_code == 200
    echoed = ctx.client.patch(f"/contracts/{cid}", headers=ctx.writer, json={
        "city": "New City", "latitude": 52.1, "longitude": 21.2,
    })
    assert echoed.json()["latitude"] is None and echoed.json()["longitude"] is None
    manual = create(ctx, latitude=3, longitude=4)
    assert ctx.client.patch(f"/contracts/{manual}", headers=ctx.writer, json={"city": "New City"}).json()["latitude"] == 3

    cid = create(ctx)
    assert confirm(ctx, cid).status_code == 200
    changed = ctx.client.patch(f"/contracts/{cid}", headers=ctx.writer, json={"latitude": 50})
    assert changed.json()["latitude"] == 50 and changed.json()["longitude"] is None
    assert read_contract(cid).geocode_provider is None

    cid = create(ctx)
    assert confirm(ctx, cid).status_code == 200
    contract = read_contract(cid)
    _merge_into_existing_contract(contract, {"location_address": "New Street"}, advertiser_fallback_applied=False)
    assert contract.latitude is None and contract.longitude is None and contract.geocode_provider is None
    contract = read_contract(cid)
    _merge_into_existing_contract(contract, {"latitude": 51, "longitude": 22}, advertiser_fallback_applied=False)
    assert contract.latitude == 51 and contract.longitude == 22 and contract.geocode_provider is None
    contract = read_contract(manual)
    _merge_into_existing_contract(contract, {"city": "Elsewhere"}, advertiser_fallback_applied=False)
    assert contract.latitude == 3 and contract.longitude == 4


def test_empty_cache_and_provider_failures(context, monkeypatch):
    ctx = context
    calls = []

    def empty(request):
        calls.append(request)
        return httpx.Response(200, json=[])

    monkeypatch.setattr(geocoding.httpx, "AsyncClient", lambda **kwargs: ctx.async_client(
        transport=httpx.MockTransport(empty), **kwargs
    ))
    cid = create(ctx)
    assert search(ctx, cid).json()["candidates"] == []
    assert search(ctx, cid).json()["candidates"] == []
    assert len(calls) == 1


def test_real_import_merge_invalidates_confirmed_coordinates(context):
    ctx = context
    cid = create(ctx, contract_number="UM-ABC")
    assert confirm(ctx, cid).status_code == 200
    result = _run_import(
        ctx.client,
        b"Nr_umowy,Najemca,Miasto,Adres,Data_wygasniecia\n"
        b"UM-ABC,SECRET CLIENT,Example City,New Street 2,2030-12-31\n",
        headers=ctx.writer,
    )
    assert result["status"] == "completed"
    saved = read_contract(cid)
    assert saved.location_address == "New Street 2"
    assert saved.latitude is None and saved.longitude is None and saved.geocode_provider is None


def test_unconfigured_geocoding_returns_503(context, monkeypatch, caplog):
    ctx = context
    cid = create(ctx)
    monkeypatch.setattr(geocoding, "get_settings", lambda: SimpleNamespace(
        geocoding_endpoint="https://nominatim.openstreetmap.org/search", geocoding_user_agent=""
    ))
    with caplog.at_level(logging.WARNING):
        assert search(ctx, cid).status_code == 503
    record = next(r for r in caplog.records if getattr(r, "geocoding_event", None) == "geocoding_config_failure")
    assert record.geocoding_reason == "invalid_user_agent"
    assert not ctx.calls


def test_geocoding_errors_are_localized_without_changing_shared_routes(context, monkeypatch):
    ctx = context
    cid = create(ctx)
    path = f"/contracts/{cid}/geocode"
    assert ctx.client.post(path, json={"consent": True}).json()["detail"] == "Zaloguj się ponownie, aby kontynuować."
    assert search(ctx, cid, headers=ctx.viewer).json()["detail"] == "read_only: Masz dostęp tylko do odczytu."
    assert search(ctx, cid, headers=ctx.outsider).json()["detail"] == "Nie znaleziono umowy."
    assert search(ctx, cid, body={"consent": False}).json()["detail"] == "Aby wyszukać adres, wyraź zgodę na jego wysłanie."
    assert confirm(ctx, cid, latitude="52").json()["detail"] == "Podaj miasto, adres i prawidłowe współrzędne."
    assert confirm(ctx, cid, city="Old").json()["detail"] == "Miasto lub adres uległy zmianie. Wyszukaj adres ponownie."
    assert search(ctx, create(ctx, city=" ")).json()["detail"] == "Uzupełnij miasto i adres."
    assert confirm(ctx, cid).status_code == 200
    assert search(ctx, cid).json()["detail"] == "Umowa ma już współrzędne."

    pending = create(ctx, location_address="Another Street")
    assert search(ctx, pending).status_code == 200
    rate_limited = search(ctx, create(ctx, location_address="Third Street"))
    assert rate_limited.status_code == 429
    assert rate_limited.headers["Retry-After"] == "1"
    assert rate_limited.json()["detail"] == "Osiągnięto limit wyszukiwania adresów. Spróbuj ponownie za chwilę."

    monkeypatch.setattr(geocoding, "get_settings", lambda: SimpleNamespace(
        geocoding_endpoint="https://geocoder.invalid/search", geocoding_user_agent=""
    ))
    assert search(ctx, pending).json()["detail"] == "Wyszukiwanie adresów jest niedostępne. Skontaktuj się z administratorem."
    # Unrelated routes retain their existing response contract.
    assert ctx.client.patch(f"/contracts/{uuid4()}", headers=ctx.writer, json={}).json()["detail"] == "Contract not found."


@pytest.mark.parametrize("endpoint", [
    "http://geocoder.invalid/search",
    "http://localhost/search",
    "http://127.0.0.1/search",
    "https://secret-user:secret-password@geocoder.invalid/secret-path",
    "https://geocoder.invalid/search?secret-query=1",
    "https://[invalid/secret-path",
])
def test_rejects_insecure_or_invalid_endpoint_without_sensitive_logs(context, monkeypatch, caplog, endpoint):
    ctx = context
    cid = create(ctx, city="SECRET_CITY", location_address="SECRET_ADDRESS")
    monkeypatch.setattr(geocoding, "get_settings", lambda: SimpleNamespace(
        geocoding_endpoint=endpoint, geocoding_user_agent="SECRET_AGENT"
    ))
    caplog.set_level(logging.DEBUG)
    response = search(ctx, cid)
    assert response.status_code == 503
    assert not ctx.calls
    records = [r for r in caplog.records if getattr(r, "geocoding_event", None) == "geocoding_config_failure"]
    assert len(records) == 1 and records[0].geocoding_reason == "invalid_endpoint"
    for sensitive in (endpoint, "secret-user", "secret-password", "secret-path", "secret-query",
                      "SECRET_CITY", "SECRET_ADDRESS", "SECRET_AGENT"):
        assert sensitive not in caplog.text


def test_provider_failure_logs_are_structured_and_redacted(context, monkeypatch, caplog):
    ctx = context
    cid = create(ctx, city="SECRET_CITY", location_address="SECRET_ADDRESS")
    caplog.set_level(logging.DEBUG)
    cases = [
        ("http_status", lambda request: httpx.Response(503, text="SECRET_BODY"), 503),
        ("invalid_response", lambda request: httpx.Response(200, text="SECRET_BODY"), None),
        ("response_too_large", lambda request: httpx.Response(200, content=b"x" * 256_001), None),
    ]

    def timeout(request):
        logging.getLogger("httpcore.connection").debug("SECRET_TRANSPORT %s", request.url)
        raise httpx.ReadTimeout("SECRET_EXCEPTION", request=request)

    def network_error(request):
        raise httpx.ConnectError("SECRET_EXCEPTION", request=request)

    cases.extend([("timeout", timeout, None), ("transport_error", network_error, None)])
    for reason, provider, status in cases:
        monkeypatch.setattr(geocoding.httpx, "AsyncClient", lambda **kwargs: ctx.async_client(
            transport=httpx.MockTransport(provider), **kwargs
        ))
        response = search(ctx, cid)
        assert response.status_code == 502
        assert response.json()["detail"] == "Nie udało się uzyskać wyników wyszukiwania adresu. Spróbuj ponownie później."
        records = [r for r in caplog.records if getattr(r, "geocoding_event", None) == "geocoding_provider_failure"]
        assert records[-1].geocoding_reason == reason
        assert records[-1].provider_status == status
        reset_rate()
    for sensitive in ("SECRET_CITY", "SECRET_ADDRESS", "SECRET_BODY", "SECRET_EXCEPTION",
                      "SECRET_TRANSPORT", "geocoder.invalid", "TestApp/1 test@example.invalid"):
        assert sensitive not in caplog.text
    logging.getLogger("httpx").info("unrelated_request_log")
    assert "unrelated_request_log" in caplog.text


def test_upstream_errors_are_explicit_and_not_cached(context, monkeypatch):
    ctx = context
    def bad(request):
        return httpx.Response(200, json=[{"lat": "nan", "lon": "1", "display_name": "Invalid"}])

    monkeypatch.setattr(geocoding.httpx, "AsyncClient", lambda **kwargs: ctx.async_client(
        transport=httpx.MockTransport(bad), **kwargs
    ))
    cid = create(ctx)
    assert search(ctx, cid).status_code == 502
    reset_rate()
    assert search(ctx, cid).status_code == 502
    reset_rate()

    def timeout(request):
        raise httpx.ReadTimeout("timeout", request=request)

    monkeypatch.setattr(geocoding.httpx, "AsyncClient", lambda **kwargs: ctx.async_client(
        transport=httpx.MockTransport(timeout), **kwargs
    ))
    assert search(ctx, cid).status_code == 502


def test_coordinate_added_while_provider_runs_cannot_be_overwritten(context, monkeypatch):
    ctx = context
    cid = create(ctx)
    started, release = Event(), Event()

    async def slow(*args):
        started.set()
        assert await asyncio.to_thread(release.wait, 10)
        return [{"latitude": 1.0, "longitude": 2.0, "label": "Found"}]

    monkeypatch.setattr(geocoding, "_fetch", slow)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(search, ctx, cid)
        try:
            assert started.wait(10)
            assert ctx.client.patch(f"/contracts/{cid}", headers=ctx.writer,
                                    json={"gps_coordinates_raw": "52, 21"}).status_code == 200
        finally:
            release.set()
        assert pending.result(timeout=10).status_code == 200
    assert confirm(ctx, cid).status_code == 409
    saved = read_contract(cid)
    assert saved.latitude is None and saved.gps_coordinates_raw == "52, 21"


def test_concurrent_requests_and_stale_provider_result(context, monkeypatch):
    ctx = context
    cid = create(ctx)
    other = create(ctx, location_address="Another Street")
    started, release = Event(), Event()

    async def slow(*args):
        started.set()
        assert await asyncio.to_thread(release.wait, 10)
        return [{"latitude": 1.0, "longitude": 2.0, "label": "Found"}]

    monkeypatch.setattr(geocoding, "_fetch", slow)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(search, ctx, cid)
        try:
            assert started.wait(10)
            assert search(ctx, other).status_code == 429
            assert ctx.client.patch(f"/contracts/{cid}", headers=ctx.writer, json={"city": "Changed"}).status_code == 200
        finally:
            release.set()
        assert pending.result(timeout=10).status_code == 200
    assert confirm(ctx, cid).status_code == 409
    assert read_contract(cid).latitude is None


def test_migration_rls_and_metadata(tmp_path):
    path = tmp_path / "geocode.sqlite"
    cfg = migration_config(f"sqlite+aiosqlite:///{path}")
    command.upgrade(cfg, "head")
    command.check(cfg)
    output = StringIO()
    cfg = migration_config("postgresql+asyncpg://unused:unused@localhost/unused")
    cfg.output_buffer = output
    command.upgrade(cfg, "0005:0006", sql=True)
    sql = output.getvalue()
    assert "ALTER TABLE geocode_rate ENABLE ROW LEVEL SECURITY" in sql
    assert "ALTER TABLE geocode_cache ENABLE ROW LEVEL SECURITY" in sql
