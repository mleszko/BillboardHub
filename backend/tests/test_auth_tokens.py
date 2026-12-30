"""Security tests for get_current_user: dev headers opt-in, issuer/audience/alg checks."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from fastapi.testclient import TestClient
from jose import jwk, jwt

from app.core import auth
from app.core.config import Settings
from app.main import app

_SUPABASE_URL = "https://project-ref.supabase.co"
_ISSUER = f"{_SUPABASE_URL}/auth/v1"
_SECRET = "test-jwt-secret-for-pytest-only"


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "SUPABASE_URL": _SUPABASE_URL,
        "supabase_jwt_secret": _SECRET,
        "ALLOW_DEV_AUTH_HEADERS": False,
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def use_settings(monkeypatch: pytest.MonkeyPatch):
    def _apply(**overrides: Any) -> Settings:
        settings = _settings(**overrides)
        monkeypatch.setattr(auth, "get_settings", lambda: settings)
        return settings

    return _apply


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def _fail(url: str, *args: object, **kwargs: object) -> None:
        calls.append(url)
        raise AssertionError(f"unexpected network fetch: {url}")

    monkeypatch.setattr(auth, "urlopen", _fail)
    auth._jwks_cache.clear()
    return calls


def _claims(**overrides: Any) -> dict[str, Any]:
    claims: dict[str, Any] = {
        "sub": "user-123",
        "email": "user@billboardhub.test",
        "aud": "authenticated",
        "iss": _ISSUER,
        "exp": int(time.time()) + 600,
    }
    claims.update(overrides)
    return {k: v for k, v in claims.items() if v is not None}


def _call(authorization: str | None = None, **dev: str | None) -> auth.UserContext:
    return asyncio.run(
        auth.get_current_user(
            authorization=authorization,
            x_dev_user_id=dev.get("user_id"),
            x_dev_user_email=dev.get("email"),
        )
    )


def _rsa_keypair(kid: str) -> tuple[str, dict[str, Any]]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    public_jwk = jwk.construct(public_pem, "RS256").to_dict()
    public_jwk.update({"kid": kid, "alg": "RS256", "use": "sig"})
    return pem, public_jwk


# --- dev headers ---------------------------------------------------------


def test_dev_headers_rejected_when_flag_disabled(use_settings) -> None:
    use_settings()
    with pytest.raises(HTTPException) as exc:
        _call(user_id="victim-user", email="victim@example.com")
    assert exc.value.status_code == 401
    assert "Dev auth headers are disabled" in exc.value.detail


def test_dev_headers_rejected_by_route_when_flag_disabled(use_settings) -> None:
    use_settings()
    client = TestClient(app)
    response = client.get(
        "/contracts",
        headers={"x-dev-user-id": "victim-user", "x-dev-user-email": "victim@example.com"},
    )
    assert response.status_code == 401


def test_dev_headers_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ALLOW_DEV_AUTH_HEADERS", raising=False)
    assert Settings(_env_file=None).allow_dev_auth_headers is False


def test_dev_headers_accepted_when_flag_enabled(use_settings) -> None:
    use_settings(ALLOW_DEV_AUTH_HEADERS=True)
    user = _call(user_id="dev-user", email="dev@example.com")
    assert user.user_id == "dev-user"
    assert user.email == "dev@example.com"


# --- HS256 (shared secret) -----------------------------------------------


def test_valid_hs256_token_accepted(use_settings) -> None:
    use_settings()
    token = jwt.encode(_claims(), _SECRET, algorithm="HS256")
    user = _call(f"Bearer {token}")
    assert user.user_id == "user-123"
    assert user.email == "user@billboardhub.test"


def test_hs256_wrong_audience_rejected(use_settings) -> None:
    use_settings()
    token = jwt.encode(_claims(aud="anon"), _SECRET, algorithm="HS256")
    with pytest.raises(HTTPException) as exc:
        _call(f"Bearer {token}")
    assert exc.value.status_code == 401
    assert "audience" in exc.value.detail.lower()


def test_hs256_missing_audience_rejected(use_settings) -> None:
    use_settings()
    token = jwt.encode(_claims(aud=None), _SECRET, algorithm="HS256")
    with pytest.raises(HTTPException) as exc:
        _call(f"Bearer {token}")
    assert exc.value.status_code == 401


def test_hs256_audience_configurable(use_settings) -> None:
    use_settings(SUPABASE_JWT_AUDIENCE="custom-aud")
    token = jwt.encode(_claims(aud="custom-aud"), _SECRET, algorithm="HS256")
    assert _call(f"Bearer {token}").user_id == "user-123"


def test_hs256_foreign_issuer_rejected(use_settings) -> None:
    use_settings()
    token = jwt.encode(_claims(iss="https://evil.example/auth/v1"), _SECRET, algorithm="HS256")
    with pytest.raises(HTTPException) as exc:
        _call(f"Bearer {token}")
    assert exc.value.status_code == 401


def test_hs256_wrong_secret_rejected(use_settings) -> None:
    use_settings()
    token = jwt.encode(_claims(), "attacker-secret", algorithm="HS256")
    with pytest.raises(HTTPException) as exc:
        _call(f"Bearer {token}")
    assert exc.value.status_code == 401


def test_unlisted_algorithm_rejected(use_settings) -> None:
    use_settings()
    token = jwt.encode(_claims(), _SECRET, algorithm="HS512")
    with pytest.raises(HTTPException) as exc:
        _call(f"Bearer {token}")
    assert exc.value.status_code == 401
    assert "algorithm" in exc.value.detail.lower()


# --- JWKS (asymmetric) ---------------------------------------------------


def test_foreign_issuer_rejected_without_fetching_jwks(use_settings, no_network) -> None:
    use_settings()
    pem, _ = _rsa_keypair("attacker-kid")
    token = jwt.encode(
        _claims(iss="https://attacker.example/auth/v1"),
        pem,
        algorithm="RS256",
        headers={"kid": "attacker-kid"},
    )
    with pytest.raises(HTTPException) as exc:
        _call(f"Bearer {token}")
    assert exc.value.status_code == 401
    assert "issuer" in exc.value.detail.lower()
    assert no_network == []


def test_jwks_rejected_when_supabase_url_not_configured(use_settings, no_network) -> None:
    use_settings(SUPABASE_URL="")
    pem, _ = _rsa_keypair("kid-1")
    token = jwt.encode(_claims(), pem, algorithm="RS256", headers={"kid": "kid-1"})
    with pytest.raises(HTTPException) as exc:
        _call(f"Bearer {token}")
    assert exc.value.status_code == 401
    assert "SUPABASE_URL" in exc.value.detail
    assert no_network == []


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def _serve_jwks(monkeypatch: pytest.MonkeyPatch, keys: list[dict[str, Any]]) -> list[str]:
    fetched: list[str] = []

    def _urlopen(url: str, timeout: float = 0) -> _FakeResponse:
        fetched.append(url)
        return _FakeResponse(json.dumps({"keys": keys}).encode())

    monkeypatch.setattr(auth, "urlopen", _urlopen)
    return fetched


def test_valid_rs256_token_from_configured_issuer_accepted(
    use_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_settings()
    pem, public_jwk = _rsa_keypair("kid-1")
    fetched = _serve_jwks(monkeypatch, [public_jwk])
    token = jwt.encode(_claims(), pem, algorithm="RS256", headers={"kid": "kid-1"})
    user = _call(f"Bearer {token}")
    assert user.user_id == "user-123"
    assert fetched == [f"{_ISSUER}/.well-known/jwks.json"]


def test_rs256_wrong_audience_rejected(use_settings, monkeypatch: pytest.MonkeyPatch) -> None:
    use_settings()
    pem, public_jwk = _rsa_keypair("kid-1")
    _serve_jwks(monkeypatch, [public_jwk])
    token = jwt.encode(_claims(aud="anon"), pem, algorithm="RS256", headers={"kid": "kid-1"})
    with pytest.raises(HTTPException) as exc:
        _call(f"Bearer {token}")
    assert exc.value.status_code == 401
    assert "audience" in exc.value.detail.lower()


def test_rs256_signed_by_unknown_key_rejected(
    use_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_settings()
    _, trusted_jwk = _rsa_keypair("kid-1")
    attacker_pem, _ = _rsa_keypair("kid-1")
    _serve_jwks(monkeypatch, [trusted_jwk])
    token = jwt.encode(_claims(), attacker_pem, algorithm="RS256", headers={"kid": "kid-1"})
    with pytest.raises(HTTPException) as exc:
        _call(f"Bearer {token}")
    assert exc.value.status_code == 401
    assert "signature" in exc.value.detail.lower()
