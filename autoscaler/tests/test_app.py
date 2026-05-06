"""HTTP surface tests: /metrics and /healthz.

Uses fastapi.testclient.TestClient so the app's lifespan actually
runs (ASGITransport on its own does not). The lifespan instantiates
the AutoscalerLoop on app.state, which /healthz reads from.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry

from autoscaler.main import Settings, create_app


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        listen_addr="127.0.0.1",
        listen_port=9303,
        exporter_url="http://10.50.0.6:9200",
        state_path=tmp_path / "state.json",
        run_loop_on_startup=False,
    )


@pytest.fixture
def app(settings: Settings):
    return create_app(
        settings=settings,
        http_client=httpx.AsyncClient(timeout=1.0),
        registry=CollectorRegistry(),
    )


def test_healthz_is_503_until_signal_arrives(app) -> None:
    with TestClient(app) as client:
        resp = client.get("/healthz")
    assert resp.status_code == 503
    body = resp.json()
    assert body["signal_fresh"] is False
    assert body["status"] == "degraded"


def test_metrics_exposes_autoscaler_namespace(app) -> None:
    with TestClient(app) as client:
        resp = client.get("/metrics")
    assert resp.status_code == 200
    assert "ci_fleet_autoscaler_decisions_total" in resp.text
    assert "ci_fleet_autoscaler_current_light_count" in resp.text
