"""Prometheus exposition parser tests."""

from __future__ import annotations

import httpx
import pytest
import respx

from autoscaler.runner_exporter_client import RunnerExporterClient, parse_metrics

SAMPLE = """\
# HELP ci_fleet_runner_online 1 if the runner is online (registered and reachable), 0 otherwise.
# TYPE ci_fleet_runner_online gauge
ci_fleet_runner_online{name="runner-light-01",runner_class="light",labels="app1,light,linux,self-hosted"} 1.0
ci_fleet_runner_online{name="runner-light-02",runner_class="light",labels="app1,light,linux,self-hosted"} 1.0
ci_fleet_runner_online{name="runner-heavy-01",runner_class="heavy",labels="app1,heavy,linux,self-hosted"} 1.0
ci_fleet_runner_online{name="runner-light-03",runner_class="light",labels="app1,light,linux,self-hosted"} 0.0
# HELP ci_fleet_runner_busy 1 if the runner is currently executing a job, 0 otherwise.
# TYPE ci_fleet_runner_busy gauge
ci_fleet_runner_busy{name="runner-light-01",runner_class="light",labels="app1,light,linux,self-hosted"} 1.0
ci_fleet_runner_busy{name="runner-light-02",runner_class="light",labels="app1,light,linux,self-hosted"} 0.0
ci_fleet_runner_busy{name="runner-heavy-01",runner_class="heavy",labels="app1,heavy,linux,self-hosted"} 0.0
ci_fleet_runner_busy{name="runner-light-03",runner_class="light",labels="app1,light,linux,self-hosted"} 0.0
# HELP ci_fleet_runner_status_last_updated_timestamp_seconds Unix timestamp of the most recent successful poll of the GitHub runners API.
# TYPE ci_fleet_runner_status_last_updated_timestamp_seconds gauge
ci_fleet_runner_status_last_updated_timestamp_seconds 1700000000.0
"""


def test_parse_metrics_extracts_only_light_runners() -> None:
    snap = parse_metrics(SAMPLE)
    names = sorted(r.name for r in snap.runners)
    assert names == ["runner-light-01", "runner-light-02", "runner-light-03"]
    assert snap.last_updated == 1700000000.0


def test_parse_metrics_classifies_online_busy_correctly() -> None:
    snap = parse_metrics(SAMPLE)
    by_name = {r.name: r for r in snap.runners}
    assert by_name["runner-light-01"].online is True
    assert by_name["runner-light-01"].busy is True
    assert by_name["runner-light-02"].online is True
    assert by_name["runner-light-02"].busy is False
    assert by_name["runner-light-03"].online is False
    assert by_name["runner-light-03"].busy is False


def test_parse_metrics_tolerates_unknown_runner_class() -> None:
    sample = """\
ci_fleet_runner_online{name="orphan",runner_class="unknown",labels=""} 1.0
ci_fleet_runner_busy{name="orphan",runner_class="unknown",labels=""} 0.0
"""
    snap = parse_metrics(sample)
    assert snap.runners == ()


def test_parse_metrics_skips_garbage_lines() -> None:
    snap = parse_metrics("not_a_metric_line\n\n#comment\n")
    assert snap.runners == ()
    assert snap.last_updated is None


@pytest.mark.asyncio
async def test_client_fetch_round_trip() -> None:
    async with httpx.AsyncClient() as http:
        client = RunnerExporterClient("http://10.50.0.6:9200", http)
        with respx.mock:
            respx.get(client.metrics_url).respond(200, text=SAMPLE)
            snap = await client.fetch()
        assert len(snap.runners) == 3
