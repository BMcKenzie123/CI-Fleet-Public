# 0020 — ci-fleet's observability scope is handoff-only

- **Status:** accepted
- **Date:** 2026-04-28

## Context

app-1 already runs Prometheus, AlertManager, and Grafana for the
existing production workload (per `RUNBOOK.md`'s "Inventory" header).
Phase 7 adds metrics surfaces to every ci-fleet component: an
exporter LXC for runner state, a `/metrics` endpoint on the
auth-helper, an `nginx-prometheus-exporter` sidecar in turbo-cache,
and `node_exporter` on every LXC and the host.

A choice point came up early in Phase 7 planning: should ci-fleet
*also* configure the monitoring stack — drop scrape configs into
Prometheus, add alert rules, deploy dashboards — or should it stop
at exposing the metrics surface and document everything for the
team that already owns the monitoring stack?

## Decision

ci-fleet's Phase 7 scope is **handoff-only**: we expose Prometheus-
format metrics endpoints and produce machine-readable + human-
readable handoff documentation. We do **not**:

- Configure Prometheus, AlertManager, or Grafana.
- Deploy any monitoring components.
- Touch the live monitoring stack in any way.

Specifically, Phase 7 produces four artifacts at
`docs/observability/`:

- `PROMETHEUS_TARGETS.md` — every endpoint, every metric, every
  label, every integration step.
- `RECOMMENDED_ALERTS.yml` — drop-in Prometheus rules file.
- `RECOMMENDED_DASHBOARDS.md` — PromQL query suggestions.
- `file_sd_targets.json` — drop-in `file_sd_configs` target list,
  regenerated on each `observability.yml` apply.

The integration team copies these into their stack on their
schedule.

## Consequences

### Positive

- **Clear ownership.** ci-fleet owns the metric *exposure*; the
  monitoring team owns the *integration*. Neither side reaches
  into the other's surface. This matches industry practice for
  multi-tenant monitoring stacks (see Google SRE Book, ch. 6:
  "Monitoring Distributed Systems" — services emit; platform
  integrates).
- **No coordination overhead on apply.** Re-running
  `observability.yml` regenerates `file_sd_targets.json` and
  re-deploys exporters but does not touch Prometheus. The
  monitoring team picks up changes when they pick them up.
- **Phase 8 is unblocked.** The autoscaler reads
  `ci_fleet_runner_*` metrics directly from
  `github-runner-exporter:9200`; it does not have to know whether
  Prometheus has been integrated yet. The scrape pool is the
  monitoring team's concern; the metric *availability* is what
  Phase 8 actually depends on.
- **Doc-driven hand-off forces clarity.** Writing
  `PROMETHEUS_TARGETS.md` made every assumption explicit. The
  alternative (push config into Prometheus directly) would have
  made implicit assumptions about file paths, reload mechanisms,
  AlertManager routing, dashboard provisioning, etc.

### Negative

- **Two-step rollout.** Operators apply ci-fleet, then hand off
  the artifacts to the monitoring team, who completes integration
  on their cadence. There is a window after `observability.yml`
  apply but before integration during which metrics flow but
  nothing is scraping. Acceptable: the ci-fleet apply is
  reproducible, and re-applies are 0-changed once integration
  catches up.
- **No automated validation that Prometheus has actually
  integrated.** The `observability-verify.yml` workflow asserts
  the metrics surface is up; it does not assert Prometheus is
  scraping it. Catching "we shipped, but the monitoring team
  hasn't integrated yet" is the operator's job, not the apply's.

### Neutral

- **The repo still has an `observability/` directory** with
  `prometheus/scrape-configs.yml` and `grafana/dashboards/*.json`
  from earlier phases. Those files are advisory — the monitoring
  team treats them the same as `RECOMMENDED_ALERTS.yml` (drop in,
  tune, replace). Phase 7 leaves the legacy artifacts in place
  rather than deleting them; treat them as starter templates.

## Alternatives considered

### Option A — full vertical integration

ci-fleet's `observability.yml` SSH into the monitoring host, drops
config files, reloads Prometheus, deploys dashboards, etc.
Rejected: violates ownership boundaries (the monitoring stack is
not ci-fleet's), introduces credentials to a system ci-fleet
otherwise doesn't touch, and tightly couples the two roadmaps.
Every monitoring stack improvement (e.g. switching Prometheus to
Grafana Mimir, moving rules to Alertmanager-side, etc.) would
become a ci-fleet PR.

### Option B — partial integration (file_sd only)

ci-fleet writes `file_sd_targets.json` directly into the
monitoring host's Prometheus directory; everything else is
handoff. Rejected: introduces the same trust boundary problem as
Option A but for less benefit. The monitoring team can copy a JSON
file as part of their normal config-pipe; doing it from inside
ci-fleet doesn't save them work, just adds a trust dependency.

### Option C — config repo PR

ci-fleet sends a PR against the monitoring stack's config repo on
each `observability.yml` apply. Rejected for Phase 7 because it
requires ci-fleet to know which repo, which reviewer, which CI
gates, which deploy mechanism — none of which are ci-fleet
concerns. Worth revisiting in Phase 7.x if the monitoring team
wants the automation; for now the PR boundary is human.

## References

- Phase 7 plan, "What ci-fleet does in Phase 7 / does not do".
- ADR-0008 — ci-fleet as infra repo (the scope-definition ADR;
  this ADR refines that scope for observability).
- Google SRE Book, ch. 6: Monitoring Distributed Systems.
