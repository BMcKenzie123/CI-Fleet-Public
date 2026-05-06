"""Read ci_fleet_runner_* metrics directly from github-runner-exporter.

ADR-0023: the autoscaler reads from the exporter's :9200/metrics
endpoint, not from Prometheus. The exporter already owns the GitHub
API token cache and emits stable label sets; routing the autoscaler
through Prometheus would couple substrate liveness to the monitoring
stack and make a Prometheus outage bring CI scaling down with it.

Parses the Prometheus exposition format we care about (a tiny
subset: only ``ci_fleet_runner_online`` and ``ci_fleet_runner_busy``
samples and the ``ci_fleet_runner_status_last_updated_timestamp_seconds``
gauge) so we don't take a hard dependency on prometheus_client's
parser, which expects bytes-with-trailing-newline and is awkward to
mock. Lines that don't match the runner-state shape are silently
skipped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from .decisions import LightRunner

SAMPLE_RE = re.compile(
    r"""
    ^
    (?P<metric>ci_fleet_runner_(?:online|busy))
    \{
    (?P<labels>[^}]+)
    \}
    \s+
    (?P<value>[0-9.eE+-]+)
    \s*$
    """,
    re.VERBOSE,
)
LAST_UPDATED_RE = re.compile(
    r"^ci_fleet_runner_status_last_updated_timestamp_seconds\s+(?P<value>[0-9.eE+-]+)\s*$"
)
LABEL_RE = re.compile(r'(\w+)="([^"]*)"')


@dataclass(frozen=True)
class ExporterSnapshot:
    runners: tuple[LightRunner, ...]
    last_updated: float | None  # seconds since epoch, exporter-side


def parse_metrics(text: str) -> ExporterSnapshot:
    """Parse a Prometheus exposition payload into the autoscaler's
    LightRunner list. Tolerant of:
      - mixed metric families (we extract only what we care about),
      - HELP/TYPE comments,
      - runners with no light/heavy class (they're dropped).
    """
    online: dict[str, int] = {}
    busy: dict[str, int] = {}
    last_updated: float | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m_lu = LAST_UPDATED_RE.match(line)
        if m_lu:
            last_updated = float(m_lu.group("value"))
            continue

        m = SAMPLE_RE.match(line)
        if not m:
            continue

        labels = dict(LABEL_RE.findall(m.group("labels")))
        runner_class = labels.get("runner_class")
        # Hard scope: autoscaler only acts on light runners. Heavy /
        # unknown runners are filtered out before the snapshot reaches
        # the decision logic so the watermark counts stay correct.
        if runner_class != "light":
            continue
        name = labels.get("name", "")
        if not name:
            continue
        try:
            value = int(float(m.group("value")))
        except ValueError:
            continue

        if m.group("metric") == "ci_fleet_runner_online":
            online[name] = value
        else:
            busy[name] = value

    runners = tuple(
        LightRunner(
            name=name,
            online=bool(online.get(name, 0)),
            busy=bool(busy.get(name, 0)),
        )
        for name in sorted(set(online) | set(busy))
    )
    return ExporterSnapshot(runners=runners, last_updated=last_updated)


class RunnerExporterClient:
    """Async wrapper around the exporter's /metrics endpoint."""

    def __init__(self, base_url: str, http_client: httpx.AsyncClient) -> None:
        self._base_url = base_url.rstrip("/")
        self._http = http_client

    @property
    def metrics_url(self) -> str:
        return f"{self._base_url}/metrics"

    async def fetch(self) -> ExporterSnapshot:
        resp = await self._http.get(self.metrics_url)
        resp.raise_for_status()
        return parse_metrics(resp.text)
