"""Shared test fixtures for the runner exporter.

Same shape as auth-helper's tests: respx mocks the network, every
test gets a fresh in-memory App key. No real credentials, no real
network calls.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from prometheus_client import CollectorRegistry

from runner_exporter.main import Settings, create_app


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
        poll_interval_seconds=3600.0,  # don't re-poll mid-test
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
def runners_payload() -> dict[str, object]:
    return {
        "total_count": 3,
        "runners": [
            {
                "id": 1,
                "name": "runner-light-01",
                "status": "online",
                "busy": False,
                "labels": [
                    {"name": "self-hosted", "type": "read-only"},
                    {"name": "linux", "type": "read-only"},
                    {"name": "app1", "type": "custom"},
                    {"name": "light", "type": "custom"},
                ],
            },
            {
                "id": 2,
                "name": "runner-heavy-01",
                "status": "online",
                "busy": True,
                "labels": [
                    {"name": "self-hosted", "type": "read-only"},
                    {"name": "linux", "type": "read-only"},
                    {"name": "app1", "type": "custom"},
                    {"name": "heavy", "type": "custom"},
                    {"name": "docker", "type": "custom"},
                ],
            },
            {
                "id": 3,
                "name": "runner-light-02",
                "status": "offline",
                "busy": False,
                "labels": [
                    {"name": "self-hosted", "type": "read-only"},
                    {"name": "linux", "type": "read-only"},
                    {"name": "app1", "type": "custom"},
                    {"name": "light", "type": "custom"},
                ],
            },
        ],
    }


@pytest.fixture
def http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=5.0)


@pytest.fixture
def registry() -> CollectorRegistry:
    return CollectorRegistry()


@pytest.fixture
def app(settings, http_client, registry):
    return create_app(settings=settings, http_client=http_client, registry=registry)
