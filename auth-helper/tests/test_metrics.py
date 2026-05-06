"""Tests for the /metrics endpoint and counter / histogram increments.

Phase 7 added prometheus_client instrumentation to the auth-helper.
These tests exercise the surface end-to-end: a TestClient hits the
public endpoints and asserts the counters move in the right direction.
"""

from __future__ import annotations

import respx
from httpx import Response


@respx.mock
def test_metrics_endpoint_serves_exposition(client) -> None:
    resp = client.get("/metrics")
    assert resp.status_code == 200
    # Counters/Histograms are present even before any traffic — they
    # initialize at zero and are exposed as soon as the registry is
    # constructed.
    assert "ci_fleet_auth_helper_token_requests_total" in resp.text
    assert "ci_fleet_auth_helper_installation_token_refreshes_total" in resp.text


@respx.mock
def test_token_request_counter_increments_on_success(
    client, installation_token_payload, registration_token_payload
) -> None:
    respx.post(
        "https://api.github.com/app/installations/222/access_tokens"
    ).mock(return_value=Response(201, json=installation_token_payload))
    respx.post(
        "https://api.github.com/orgs/acme/actions/runners/registration-token"
    ).mock(return_value=Response(201, json=registration_token_payload))

    resp = client.post("/registration-token", json={})
    assert resp.status_code == 200

    metrics = client.get("/metrics").text
    assert (
        'ci_fleet_auth_helper_token_requests_total{result="success"} 1.0'
        in metrics
    )


@respx.mock
def test_token_request_counter_increments_on_error(client) -> None:
    respx.post(
        "https://api.github.com/app/installations/222/access_tokens"
    ).mock(return_value=Response(401, json={"message": "Bad credentials"}))

    resp = client.post("/registration-token", json={})
    assert resp.status_code == 502

    metrics = client.get("/metrics").text
    assert (
        'ci_fleet_auth_helper_token_requests_total{result="error"} 1.0'
        in metrics
    )
    # The installation-token failure also bumps the GitHub-API error
    # counter — that's the metric SREs alert on for upstream issues.
    assert (
        'ci_fleet_auth_helper_github_api_requests_total{result="error"} 1.0'
        in metrics
    )
