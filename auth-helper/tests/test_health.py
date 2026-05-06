"""Health endpoint smoke tests."""

from __future__ import annotations

import respx
from fastapi.testclient import TestClient
from httpx import Response

from auth_helper.main import Settings, create_app


def _settings_with_warmup(base: Settings) -> Settings:
    return base.model_copy(update={"warmup_on_startup": True})


def test_healthz_returns_ok(client) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["app_id"] == "111"
    assert body["installation_valid"] is False


@respx.mock
def test_healthz_starts_invalid_when_warmup_fails(settings, http_client) -> None:
    """If GitHub rejects the JWT at startup, /healthz reflects that."""
    respx.post(
        "https://api.github.com/app/installations/222/access_tokens"
    ).mock(return_value=Response(401, json={"message": "Bad credentials"}))

    app = create_app(
        settings=_settings_with_warmup(settings), http_client=http_client
    )
    with TestClient(app) as c:
        response = c.get("/healthz")

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "ok"
    assert body["installation_valid"] is False


@respx.mock
def test_healthz_reports_valid_after_successful_warmup(
    settings, http_client, installation_token_payload
) -> None:
    """When the warm-up exchange succeeds, /healthz reports
    installation_valid=true immediately — without any prior
    /registration-token call. This is what the Ansible role's
    readiness check relies on.
    """
    respx.post(
        "https://api.github.com/app/installations/222/access_tokens"
    ).mock(return_value=Response(201, json=installation_token_payload))

    app = create_app(
        settings=_settings_with_warmup(settings), http_client=http_client
    )
    with TestClient(app) as c:
        response = c.get("/healthz")

    assert response.json()["installation_valid"] is True
