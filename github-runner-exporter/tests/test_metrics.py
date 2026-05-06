"""Tests for the polling logic and the Prometheus metrics surface.

Most tests construct the dependency graph (settings + http_client +
gh_client + poller + metrics) directly and ``await`` ``poll_once``,
which is far simpler than wrapping the full lifespan + TestClient
around what is fundamentally a single async call.

A separate end-to-end test does spin up TestClient with
``warmup_on_startup=True`` so the /metrics and /healthz endpoints
themselves are exercised against a real ASGI dispatch.
"""

from __future__ import annotations

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from httpx import Response
from prometheus_client import CollectorRegistry, generate_latest

from runner_exporter.main import (
    GitHubAppClient,
    RunnerExporterMetrics,
    RunnerPoller,
    _classify_runner,
    create_app,
)


def _scrape(registry: CollectorRegistry) -> str:
    return generate_latest(registry).decode()


def _build(settings, http_client, registry):
    metrics = RunnerExporterMetrics(registry)
    gh = GitHubAppClient(settings, http_client)
    return RunnerPoller(settings, http_client, gh, metrics), metrics


def test_classify_runner_picks_class_from_labels() -> None:
    assert _classify_runner([{"name": "self-hosted"}, {"name": "light"}]) == "light"
    assert _classify_runner([{"name": "heavy"}, {"name": "docker"}]) == "heavy"
    assert _classify_runner([{"name": "self-hosted"}]) == "unknown"


@respx.mock
async def test_poll_once_populates_metrics(
    settings, http_client, registry, installation_token_payload, runners_payload
) -> None:
    respx.post(
        "https://api.github.com/app/installations/222/access_tokens"
    ).mock(return_value=Response(201, json=installation_token_payload))
    respx.get(
        "https://api.github.com/orgs/acme/actions/runners"
    ).mock(return_value=Response(200, json=runners_payload))

    poller, _ = _build(settings, http_client, registry)
    await poller.poll_once()

    body = _scrape(registry)
    online_lines = [
        line for line in body.splitlines() if line.startswith("ci_fleet_runner_online{")
    ]
    busy_lines = [
        line for line in body.splitlines() if line.startswith("ci_fleet_runner_busy{")
    ]
    assert len(online_lines) == 3
    assert len(busy_lines) == 3
    assert any(
        'name="runner-light-01"' in line
        and 'runner_class="light"' in line
        and line.endswith(" 1.0")
        for line in online_lines
    )
    assert any(
        'name="runner-heavy-01"' in line
        and 'runner_class="heavy"' in line
        and line.endswith(" 1.0")
        for line in busy_lines
    )
    assert any(
        'name="runner-light-02"' in line and line.endswith(" 0.0")
        for line in online_lines
    )
    assert poller.last_poll_ok is True
    assert (
        'ci_fleet_github_api_requests_total{result="success"} 1.0' in body
    )


@respx.mock
async def test_disappeared_runner_drops_series(
    settings, http_client, registry, installation_token_payload, runners_payload
) -> None:
    """Phase 8 autoscaling adds and removes runners; their series
    must stop emitting rather than freeze at the last value."""
    respx.post(
        "https://api.github.com/app/installations/222/access_tokens"
    ).mock(return_value=Response(201, json=installation_token_payload))
    route = respx.get(
        "https://api.github.com/orgs/acme/actions/runners"
    ).mock(return_value=Response(200, json=runners_payload))

    poller, _ = _build(settings, http_client, registry)
    await poller.poll_once()

    body = _scrape(registry)
    assert body.count("ci_fleet_runner_online{") == 3

    route.mock(
        return_value=Response(
            200,
            json={"total_count": 1, "runners": [runners_payload["runners"][0]]},
        )
    )
    await poller.poll_once()

    body = _scrape(registry)
    assert body.count("ci_fleet_runner_online{") == 1
    assert "runner-heavy-01" not in body
    assert "runner-light-02" not in body


@respx.mock
async def test_api_error_increments_counter_and_keeps_stale_data(
    settings, http_client, registry, installation_token_payload, runners_payload
) -> None:
    respx.post(
        "https://api.github.com/app/installations/222/access_tokens"
    ).mock(return_value=Response(201, json=installation_token_payload))
    route = respx.get(
        "https://api.github.com/orgs/acme/actions/runners"
    ).mock(return_value=Response(200, json=runners_payload))

    poller, _ = _build(settings, http_client, registry)
    await poller.poll_once()
    assert poller.last_poll_ok is True

    route.mock(return_value=Response(503, json={"message": "upstream"}))
    await poller.poll_once()
    assert poller.last_poll_ok is False

    body = _scrape(registry)
    # Stale data still served.
    assert "runner-light-01" in body
    # Error counter present.
    assert 'ci_fleet_github_api_requests_total{result="error"} 1.0' in body
    assert 'ci_fleet_github_api_requests_total{result="success"} 1.0' in body


@respx.mock
def test_metrics_endpoint_serves_exposition(
    key_file, installation_token_payload, runners_payload
) -> None:
    """End-to-end: a real ASGI dispatch hits /metrics and /healthz."""
    from runner_exporter.main import Settings

    respx.post(
        "https://api.github.com/app/installations/222/access_tokens"
    ).mock(return_value=Response(201, json=installation_token_payload))
    respx.get(
        "https://api.github.com/orgs/acme/actions/runners"
    ).mock(return_value=Response(200, json=runners_payload))

    settings = Settings(
        app_id="111",
        installation_id="222",
        org_name="acme",
        private_key_path=key_file,
        poll_interval_seconds=3600.0,
        warmup_on_startup=True,
    )
    http_client = httpx.AsyncClient(timeout=5.0)
    registry = CollectorRegistry()
    app = create_app(settings=settings, http_client=http_client, registry=registry)

    with TestClient(app) as client:
        metrics_resp = client.get("/metrics")
        assert metrics_resp.status_code == 200
        assert "ci_fleet_runner_online{" in metrics_resp.text
        assert metrics_resp.headers["content-type"].startswith("text/plain")

        health_resp = client.get("/healthz")
        assert health_resp.status_code == 200
        body = health_resp.json()
        assert body["last_poll_ok"] is True
        assert body["last_poll_at"] is not None


@pytest.mark.parametrize(
    "labels,expected",
    [
        ([{"name": "self-hosted"}, {"name": "light"}], "light"),
        ([{"name": "self-hosted"}, {"name": "HEAVY"}], "heavy"),
        ([{"name": "custom"}], "unknown"),
        ([], "unknown"),
    ],
)
def test_classify_runner_case_insensitive(labels, expected) -> None:
    assert _classify_runner(labels) == expected
