from __future__ import annotations

import json
from dataclasses import dataclass
from time import monotonic
from urllib.error import URLError
from urllib.request import urlopen

from fastapi import Depends, Header, HTTPException, status
from jose import ExpiredSignatureError, JWTError, jwt
from jose.exceptions import JWTClaimsError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.models import Profile

_JWKS_CACHE_TTL_SECONDS = 300.0
_jwks_cache: dict[str, tuple[float, list[dict[str, object]]]] = {}

# Explicit algorithm allowlists: never trust the token header's `alg` on its own.
_JWKS_ALGORITHMS = ("RS256", "ES256")
_SECRET_ALGORITHMS = ("HS256",)
_DECODE_OPTIONS = {
    "verify_aud": True,
    "verify_iss": True,
    "require_aud": True,
    "require_exp": True,
    "require_sub": True,
}


@dataclass
class UserContext:
    user_id: str
    email: str | None


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


def _expected_issuer(settings: Settings) -> str | None:
    base = settings.supabase_url.strip().rstrip("/")
    if not base:
        return None
    return f"{base}/auth/v1"


def _fetch_jwks_keys(issuer_url: str) -> list[dict[str, object]]:
    """Fetch JWKS for the *configured* Supabase issuer (never a token-supplied URL)."""
    now = monotonic()
    cached = _jwks_cache.get(issuer_url)
    if cached and (now - cached[0]) < _JWKS_CACHE_TTL_SECONDS:
        return cached[1]

    jwks_url = f"{issuer_url.rstrip('/')}/.well-known/jwks.json"
    try:
        with urlopen(jwks_url, timeout=5) as resp:  # noqa: S310
            payload = json.loads(resp.read().decode("utf-8"))
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise _unauthorized("Unable to fetch Supabase JWKS.") from exc

    keys_raw = payload.get("keys") if isinstance(payload, dict) else None
    if not isinstance(keys_raw, list):
        raise _unauthorized("Invalid Supabase JWKS payload.")
    keys = [k for k in keys_raw if isinstance(k, dict)]
    _jwks_cache[issuer_url] = (now, keys)
    return keys


def _decode_with_supabase_jwks(
    token: str, header: dict[str, object], settings: Settings
) -> dict[str, object]:
    expected_issuer = _expected_issuer(settings)
    if not expected_issuer:
        raise _unauthorized("Server auth misconfigured: SUPABASE_URL is not set.")

    algorithm = str(header.get("alg") or "").strip().upper()
    if algorithm not in _JWKS_ALGORITHMS:
        raise _unauthorized("Unsupported token algorithm.")

    try:
        claims = jwt.get_unverified_claims(token)
    except JWTError as exc:
        raise _unauthorized("Token decode failed.") from exc

    # Check issuer before any network call so foreign tokens never trigger a JWKS fetch.
    if str(claims.get("iss") or "") != expected_issuer:
        raise _unauthorized("Token issuer is not trusted.")

    key_id = str(header.get("kid") or "").strip()
    keys = _fetch_jwks_keys(expected_issuer)
    candidate_keys = [k for k in keys if str(k.get("kid") or "") == key_id] if key_id else keys
    candidate_keys = [
        k for k in candidate_keys if not k.get("alg") or str(k.get("alg")).upper() == algorithm
    ]
    if not candidate_keys:
        raise _unauthorized("No matching JWKS key for token.")

    last_error: JWTError | None = None
    for jwk_key in candidate_keys:
        try:
            return jwt.decode(
                token,
                jwk_key,
                algorithms=[algorithm],
                audience=settings.supabase_jwt_audience,
                issuer=expected_issuer,
                options=_DECODE_OPTIONS,
            )
        except ExpiredSignatureError as exc:
            raise _unauthorized("Token expired.") from exc
        except JWTClaimsError as exc:
            raise _unauthorized(f"Token claims invalid: {exc}") from exc
        except JWTError as exc:
            last_error = exc

    raise _unauthorized("Token signature verification failed.") from last_error


def _decode_with_secret(token: str, settings: Settings) -> dict[str, object]:
    expected_issuer = _expected_issuer(settings)
    options = dict(_DECODE_OPTIONS)
    if not expected_issuer:
        # Without SUPABASE_URL the shared secret is the only trust anchor.
        options["verify_iss"] = False
    try:
        return jwt.decode(
            token,
            settings.supabase_jwt_secret,
            algorithms=list(_SECRET_ALGORITHMS),
            audience=settings.supabase_jwt_audience,
            issuer=expected_issuer,
            options=options,
        )
    except ExpiredSignatureError as exc:
        raise _unauthorized("Token expired.") from exc
    except JWTClaimsError as exc:
        raise _unauthorized(f"Token claims invalid: {exc}") from exc
    except JWTError as exc:
        raise _unauthorized("Token signature verification failed.") from exc


async def get_current_user(
    authorization: str | None = Header(default=None),
    x_dev_user_id: str | None = Header(default=None),
    x_dev_user_email: str | None = Header(default=None),
) -> UserContext:
    """
    Decode Supabase JWT from Authorization header.
    x-dev-user-id / x-dev-user-email are honoured only when ALLOW_DEV_AUTH_HEADERS=true
    (local development / tests).
    """
    settings = get_settings()

    if not authorization:
        if x_dev_user_id:
            if settings.allow_dev_auth_headers:
                return UserContext(user_id=x_dev_user_id, email=x_dev_user_email)
            raise _unauthorized(
                "Dev auth headers are disabled; send 'Authorization: Bearer <Supabase access token>'."
            )
        raise _unauthorized("Missing Authorization header")

    if not authorization.lower().startswith("bearer "):
        raise _unauthorized("Invalid authorization scheme")

    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise _unauthorized("Missing bearer token")

    try:
        token_header = jwt.get_unverified_header(token)
    except JWTError as exc:
        raise _unauthorized("Token decode failed") from exc

    alg = str(token_header.get("alg") or "").upper()
    if alg in _SECRET_ALGORITHMS:
        if not settings.supabase_jwt_secret:
            raise _unauthorized("Server auth misconfigured: SUPABASE_JWT_SECRET is not set.")
        payload = _decode_with_secret(token, settings)
    elif alg in _JWKS_ALGORITHMS:
        payload = _decode_with_supabase_jwks(token, token_header, settings)
    else:
        raise _unauthorized("Unsupported token algorithm.")

    user_id = payload.get("sub")
    if not user_id or not isinstance(user_id, str):
        raise _unauthorized("Token missing subject")

    email = payload.get("email")
    return UserContext(user_id=user_id, email=email if isinstance(email, str) else None)


async def ensure_profile(
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserContext:
    email = user.email or "unknown@example.com"
    existing = await db.get(Profile, user.user_id)
    if existing is None:
        db.add(Profile(user_id=user.user_id, email=email))
        try:
            await db.commit()
        except IntegrityError:
            # Concurrent first requests for the same user can race here.
            # If another request already inserted the profile, continue safely.
            await db.rollback()
            existing = await db.get(Profile, user.user_id)
            if existing is None:
                raise

    if existing is not None and user.email and existing.email != user.email:
        existing.email = user.email
        await db.commit()
    return user
