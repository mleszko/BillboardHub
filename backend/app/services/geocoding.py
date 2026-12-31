"""Explicit, single-address public geocoding. Never called by import or background jobs."""

import fcntl
import hashlib
import json
import logging
import math
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.models import Contract, GeocodeCache
from app.services.location_assessment import location_inputs

_CACHE_SECONDS = 30 * 24 * 60 * 60
_LOCK_ID = 1729038191
logger = logging.getLogger("uvicorn.error")
_provider_request = ContextVar("geocoding_provider_request", default=False)


class _ProviderLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _provider_request.get()


# httpx logs the full request URL at INFO; httpcore debug traces can contain
# connection details. Suppress only these logs in the geocoding task's context.
for _logger_name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2",
                     "httpcore.proxy", "httpcore.socks"):
    logging.getLogger(_logger_name).addFilter(_ProviderLogFilter())


def _failure(event: str, reason: str, status: int | None = None) -> None:
    logger.warning(
        "%s reason=%s provider_status=%s", event, reason, status,
        extra={"geocoding_event": event, "geocoding_reason": reason, "provider_status": status},
    )


class _ResponseTooLarge(ValueError):
    pass


def has_coordinates(contract: Contract) -> bool:
    from app.services.import_processor import _extract_google_coords_from_url, _parse_gps_coordinate_pair

    raw = contract.gps_coordinates_raw or ""
    return (
        contract.latitude is not None or contract.longitude is not None
        or location_inputs(contract) is not None
        or _parse_gps_coordinate_pair(raw) is not None
        or _extract_google_coords_from_url(raw) is not None
    )


def prepare_location_change(contract: Contract, changes: dict) -> set[str]:
    """Clear only previously confirmed geocodes, before applying manual/import values."""
    if not contract.geocode_provider:
        return set()
    address_changed = any(
        name in changes and changes[name] != getattr(contract, name)
        for name in ("city", "location_address")
    )
    coordinates_changed = any(
        name in changes and changes[name] != getattr(contract, name)
        for name in ("latitude", "longitude")
    )
    location_changed = any(
        name in changes and changes[name] != getattr(contract, name)
        for name in ("city", "location_address", "latitude", "longitude", "gps_coordinates_raw")
    )
    if not location_changed:
        return set()
    # Do not combine a new manual coordinate with half of an old geocode.
    contract.latitude = None
    contract.longitude = None
    contract.geocode_provider = None
    contract.geocode_confirmed_by = None
    contract.geocode_confirmed_at = None
    contract.geocode_city = None
    contract.geocode_address = None
    # Full-form updates often echo old coordinates while changing the address. Do not
    # accidentally reclassify those stale coordinates as newly entered manual GPS.
    return {"latitude", "longitude"} if address_changed and not coordinates_changed else set()


@asynccontextmanager
async def _rate_guard(db: AsyncSession):
    """Hold a cross-worker lock while the request runs; persist timing independently.

    PostgreSQL session advisory locks survive the reservation commit. SQLite uses an
    OS lock alongside its shared database file, plus the same durable DB timestamp.
    """
    engine = db.bind
    dialect = engine.dialect.name
    file_handle = None
    async with engine.connect() as conn:
        locked = False
        attempted = False
        try:
            if dialect == "postgresql":
                locked = bool(await conn.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": _LOCK_ID}))
                await conn.commit()
            elif dialect == "sqlite":
                database = engine.url.database
                if not database or database == ":memory:":
                    _failure("geocoding_config_failure", "sqlite_not_file_backed")
                    raise HTTPException(503, "Wyszukiwanie adresów jest niedostępne. Skontaktuj się z administratorem.")
                file_handle = open(str(Path(database).resolve()) + ".geocode.lock", "a")
                try:
                    fcntl.flock(file_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                except BlockingIOError:
                    pass
            else:
                _failure("geocoding_config_failure", "unsupported_database")
                raise HTTPException(503, "Wyszukiwanie adresów jest niedostępne. Skontaktuj się z administratorem.")
            if not locked:
                raise HTTPException(429, "Trwa inne wyszukiwanie adresu. Spróbuj ponownie za chwilę.", headers={"Retry-After": "1"})

            now = ("EXTRACT(EPOCH FROM clock_timestamp())" if dialect == "postgresql"
                   else "(julianday('now') - 2440587.5) * 86400.0")
            await conn.execute(text(
                "INSERT INTO geocode_rate (id, last_request) VALUES (1, 0) ON CONFLICT (id) DO NOTHING"
            ))
            result = await conn.execute(text(
                f"UPDATE geocode_rate SET last_request = {now} "
                f"WHERE id = 1 AND last_request <= {now} - 1.0"
            ))
            await conn.commit()
            if result.rowcount != 1:
                raise HTTPException(429, "Osiągnięto limit wyszukiwania adresów. Spróbuj ponownie za chwilę.", headers={"Retry-After": "1"})
            attempted = True
            yield
        finally:
            try:
                if locked:
                    # Completion-based spacing is conservative for slow requests.
                    if attempted:
                        await conn.execute(text(f"UPDATE geocode_rate SET last_request = {now} WHERE id = 1"))
                    if dialect == "postgresql":
                        await conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _LOCK_ID})
                    await conn.commit()
            except BaseException:
                # Never return a PostgreSQL session holding an advisory lock to the pool.
                await conn.invalidate()
                raise
            finally:
                if file_handle is not None:
                    if locked:
                        fcntl.flock(file_handle, fcntl.LOCK_UN)
                    file_handle.close()


async def _fetch(endpoint: str, user_agent: str, city: str, address: str) -> list[dict]:
    token = _provider_request.set(True)
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=False, trust_env=False) as client:
            async with client.stream(
                "GET", endpoint,
                params={"street": address, "city": city, "format": "jsonv2", "limit": 5},
                headers={"User-Agent": user_agent, "Accept": "application/json"},
            ) as response:
                response.raise_for_status()
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > 256_000:
                        raise _ResponseTooLarge()
        payload = json.loads(content)
        if not isinstance(payload, list) or len(payload) > 5:
            raise ValueError("Invalid response")
        candidates = []
        for item in payload:
            if not isinstance(item, dict) or not isinstance(item.get("display_name"), str):
                raise ValueError("Invalid result")
            if isinstance(item.get("lat"), bool) or isinstance(item.get("lon"), bool):
                raise ValueError("Invalid coordinate")
            lat, lon = float(item["lat"]), float(item["lon"])
            label = item["display_name"].strip()
            if not math.isfinite(lat) or not math.isfinite(lon) or not -90 <= lat <= 90 or not -180 <= lon <= 180 or not label or len(label) > 2000:
                raise ValueError("Invalid result")
            candidates.append({"latitude": lat, "longitude": lon, "label": label})
        return candidates
    except httpx.TimeoutException:
        _failure("geocoding_provider_failure", "timeout")
    except httpx.HTTPStatusError as exc:
        _failure("geocoding_provider_failure", "http_status", exc.response.status_code)
    except httpx.HTTPError:
        _failure("geocoding_provider_failure", "transport_error")
    except httpx.InvalidURL:
        _failure("geocoding_provider_failure", "invalid_endpoint")
    except _ResponseTooLarge:
        _failure("geocoding_provider_failure", "response_too_large")
    except (ValueError, TypeError, KeyError):
        _failure("geocoding_provider_failure", "invalid_response")
    finally:
        _provider_request.reset(token)
    raise HTTPException(502, "Nie udało się uzyskać wyników wyszukiwania adresu. Spróbuj ponownie później.") from None


async def search(db: AsyncSession, organization_id: str, city: str, address: str) -> list[dict]:
    settings = get_settings()
    endpoint = settings.geocoding_endpoint.strip()
    agent = settings.geocoding_user_agent.strip()
    try:
        parsed = urlsplit(endpoint)
        valid_endpoint = (
            parsed.scheme == "https" and bool(parsed.hostname) and parsed.port != 0
            and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment
            and endpoint.isascii() and all(32 < ord(char) < 127 for char in endpoint)
        )
    except ValueError:
        valid_endpoint = False
    valid_agent = bool(agent) and agent.isascii() and all(32 <= ord(char) < 127 for char in agent)
    if not valid_endpoint or not valid_agent:
        _failure("geocoding_config_failure", "invalid_endpoint" if not valid_endpoint else "invalid_user_agent")
        raise HTTPException(503, "Wyszukiwanie adresów jest niedostępne. Skontaktuj się z administratorem.")
    key = hashlib.sha256(json.dumps(
        [organization_id, endpoint, city, address], ensure_ascii=False
    ).encode()).hexdigest()
    cached = await db.scalar(select(GeocodeCache).where(
        GeocodeCache.key == key, GeocodeCache.expires_at > time.time()
    ))
    if cached is not None:
        return cached.candidates
    async with _rate_guard(db):
        candidates = await _fetch(endpoint, agent, city, address)
    # Provider errors are not cached; an empty successful list is.
    dialect = db.bind.dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    await db.execute(delete(GeocodeCache).where(GeocodeCache.expires_at <= time.time()))
    stmt = insert(GeocodeCache).values(key=key, expires_at=time.time() + _CACHE_SECONDS, candidates=candidates)
    await db.execute(stmt.on_conflict_do_update(
        index_elements=["key"], set_={"expires_at": stmt.excluded.expires_at, "candidates": stmt.excluded.candidates}
    ))
    await db.commit()
    return candidates
