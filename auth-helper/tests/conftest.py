"""Shared test fixtures.

The auth-helper tests must run with no network access, so every fixture
that involves an HTTP client wires it up against an in-memory respx
mock. The GitHub App private key is generated fresh for each test
session (we never load real key material in tests).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from auth_helper.main import Settings, create_app


@pytest.fixture(scope="session")
def rsa_private_key_pem() -> bytes:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


@pytest.fixture
def key_file(tmp_path: Path, rsa_private_key_pem: bytes) -> Path:
    p = tmp_path / "gh-app.pem"
    p.write_bytes(rsa_private_key_pem)
    return p


@pytest.fixture
def settings(key_file: Path) -> Settings:
    return Settings(
        app_id="111",
        installation_id="222",
        org_name="acme",
        private_key_path=key_file,
        # Default off in tests: per-test respx mocks are not active
        # when the TestClient lifespan runs from a fixture, so the
        # warm-up call would slip past the mock and try the network.
        warmup_on_startup=False,
    )


@pytest.fixture
def installation_token_payload() -> dict[str, str]:
    expires = datetime.now(UTC) + timedelta(hours=1)
    return {
        "token": "ghs_install_xxx",
        "expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


@pytest.fixture
def registration_token_payload() -> dict[str, str]:
    expires = datetime.now(UTC) + timedelta(seconds=60)
    return {
        "token": "ghr_register_yyy",
        "expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


@pytest.fixture
def http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=5.0)


@pytest.fixture
def app(settings: Settings, http_client: httpx.AsyncClient):
    return create_app(settings=settings, http_client=http_client)


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c
