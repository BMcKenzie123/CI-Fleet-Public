# 0023 — Autoscaler reads runner state from the exporter, not Prometheus

- **Status:** accepted
- **Date:** 2026-04-29

## Context

Phase 8b's autoscaler needs a runner-state signal: how many light
runners are online, how many are busy. There are two obvious
sources on app-1 today:

1. **github-runner-exporter** at `10.50.0.6:9200`. Polls GitHub's
   `/orgs/{org}/actions/runners` API every 30 s, exposes
   `ci_fleet_runner_online{}` / `ci_fleet_runner_busy{}` gauges as
   Prometheus exposition.
2. **The integration team's Prometheus** (host network namespace).
   Running PromQL against it (`count(ci_fleet_runner_online == 1
   and ci_fleet_runner_busy == 0)`) gives the same answer with
   richer query semantics.

Option 2 is operationally tempting — Prometheus is The Database For
Time Series, and the autoscaler's decisions are inherently
time-series queries. Option 1 means re-implementing a sliver of
exposition parsing.

The trade-off the team weighed:

- **Coupling.** Routing the autoscaler through Prometheus couples
  CI substrate liveness to the monitoring stack. A Prometheus
  outage (config push gone wrong, scrape pool reload, the
  monitoring team rebuilding their cluster) takes the autoscaler
  with it. Substrate availability is a higher SLO than monitoring
  availability — we shouldn't invert that.
- **Latency.** Prometheus's scrape interval (15-30 s) plus its
  query evaluation interval is in the same ballpark as the
  exporter's own poll cadence; routing through Prometheus adds
  no fidelity.
- **Failure semantics.** When the exporter fails the autoscaler
  should freeze on the last known state and emit
  `ci_fleet_autoscaler_decisions_total{action="error",reason="signal_unavailable"}`.
  That's the same behaviour we want when the exporter is down —
  collapsing the two failure modes into one is simpler than
  distinguishing "exporter down" vs "Prometheus down".
- **Repository ownership.** The monitoring stack is not in
  ci-fleet's scope (ADR-0020). Reading from it would create a
  reverse coupling — substrate changes that would break Prometheus
  contracts wouldn't be caught at this repo's CI boundary.

Parsing the exposition format isn't free either: prometheus_client
has a parser, but it expects bytes-with-trailing-newline and is
awkward to mock. The autoscaler only needs three metric families;
a 30-line regex parser is justified.

## Decision

The autoscaler reads `ci_fleet_runner_*` directly from
`http://10.50.0.6:9200/metrics` every `poll_interval` seconds
(default 15 s). It parses the Prometheus exposition format with a
small, autoscaler-internal regex parser
(`autoscaler/runner_exporter_client.py`). Failures are surfaced
as `decisions_total{action="error",reason="signal_unavailable"}`
and flip `/healthz` to 503; the loop does not make decisions on
stale data.

## Consequences

### Positive

- Substrate liveness is decoupled from monitoring stack liveness.
- One round-trip per poll, instead of one HTTP scrape + one PromQL
  evaluation.
- The autoscaler's signal-failure mode becomes a single, clearly
  named metric.

### Negative

- Re-implements ~30 lines of exposition parsing the prometheus
  ecosystem already has. We accept this cost; the parser is
  unit-tested.
- If the autoscaler ever needs to reason over multi-window
  rates (`rate(...[5m])` style), it has to compute that itself.
  The watermark logic is gauge-only by design (ADR-0022) so this
  doesn't bite today.

### Neutral

- The exporter remains the single source of truth for "what does
  GitHub say about our fleet". Prometheus also scrapes the
  exporter; both consumers see the same numbers, just on different
  cadences.

## Alternatives considered

### PromQL queries

Have the autoscaler issue PromQL HTTP queries against the
integration team's Prometheus. Cleanest semantically; couples
substrate to monitoring. Rejected for the reasons above.

### Webhook from GitHub

Subscribe to the org's `workflow_run` and `workflow_job` webhooks
and maintain runner state from the events. Faster than polling but
requires opening an inbound endpoint, signing-secret handling, and
event-replay-after-outage logic. Out of scope for Phase 8b.

### Kubernetes-style watch

Long-polling the GitHub API. The API doesn't support it; would
have to be implemented at the exporter, then served to the
autoscaler. Too much new surface for Phase 8b's scope.

## References

- ADR-0019 — Exporter in its own LXC.
- ADR-0020 — Observability handoff scope.
- ADR-0022 — Pool-with-watermarks autoscaler.
- `autoscaler/autoscaler/runner_exporter_client.py` — implementation.
