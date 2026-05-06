# 0019 — github-runner-exporter is a separate LXC, not an auth-helper extension

- **Status:** accepted
- **Date:** 2026-04-28

## Context

Phase 7 needs to surface every runner's state — registered, online,
busy — as Prometheus metrics. That state lives in GitHub's
organization Actions runners API, not on app-1; some component on
app-1 has to poll the API and re-emit as `ci_fleet_runner_*` series.

The component needs the same authentication that `auth-helper`
uses: a 10-minute JWT signed with the GitHub App's private key
(`/etc/ci-fleet/gh-app.pem`), exchanged for an installation access
token, used to call `/orgs/{org}/actions/runners`. The
authentication path is identical; the consumed endpoint is
different.

Two shapes were on the table:

1. **Extend `auth-helper`** with a polling loop and a `/metrics`
   endpoint. Saves an LXC. Co-locates the App key access. Mixes
   concerns (token issuance + observability) in one process.
2. **Stand up a new LXC** named `github-runner-exporter` running a
   separate FastAPI service that mints its own installation token,
   polls the runners API, and exposes `/metrics`. New LXC, new
   profile, ~150 lines of Python.

## Decision

We deploy `github-runner-exporter` as a separate LXC at
`10.50.0.6:9200` on `lxdbr-ci`. Substrate-declared profile
`github-runner-exporter` (in `lxd_state.yml`) owns the static IP,
bridge attachment, `raw.idmap "both 0 0"`, and the read-only
bind-mount of `/etc/ci-fleet/gh-app.pem`. The Ansible role
`github_actions_exporter` (existing stub from Phase 0, fleshed out
in Phase 7) builds and runs the service.

Both services run independently from the same App key; neither
depends on the other being up.

## Consequences

### Positive

- **Failure isolation.** A bug in token issuance does not take
  runner-state visibility down. A bug in the polling loop does not
  block new ephemeral runners from registering. The two services
  fail independently.
- **Single-purpose code surfaces.** `auth-helper`'s code is "mint
  registration tokens"; the exporter's code is "poll runners API
  + expose Prometheus metrics". Adding metrics namespacing to one
  doesn't change the other.
- **Standard observability shape.** Industry-standard exporters are
  single-purpose processes (`node_exporter`, `mysqld_exporter`,
  `nginx-prometheus-exporter`, etc.). A reader skimming the
  ci-fleet topology recognizes the pattern.
- **Polling cadence is the exporter's concern, not auth-helper's.**
  The exporter polls every 30 seconds; that pacing has nothing to
  do with how often runners request registration tokens. Mixing
  the two would mean either co-pacing them artificially or
  carrying two background loops in the same process.

### Negative

- **One more LXC** to operate, monitor, and update. Cost is small
  (a few hundred MB of RAM, no compute load between polls); the
  operational pattern matches `auth-helper` so there's no new
  knowledge required.
- **Two services share the App key bind-mount.** Both LXCs have
  the same `raw.idmap "both 0 0"` and the same read-only mount of
  `/etc/ci-fleet/gh-app.pem`. Acceptable per the existing
  ADR-0009 pattern; the App key already has narrow permissions
  (org-runners + actions:read).

### Neutral

- **Two installation tokens** instead of one. Both services
  exchange the App JWT for an installation token independently.
  This roughly doubles the installation-token exchange traffic
  but stays orders of magnitude under the App rate limit
  (5000 req/h).
- **Both services must be re-applied on App key rotation.** The
  existing `scripts/rotate-app-key.sh` already iterates over
  consumers; this ADR adds one more entry.

## Alternatives considered

### Option A — extend auth-helper

Drop a polling loop into the existing auth-helper FastAPI app and
add a `/metrics` endpoint that includes runner state alongside the
auth-helper's own counters. Saves one LXC, one role, and one
Dockerfile.

Rejected because:

- A bug in either feature kills the other. The runner fleet's
  health and the runner fleet's *visibility* would share a
  failure domain.
- The auth-helper is a hot path: every ephemeral runner re-spawn
  hits its `/registration-token`. Adding a 30-second polling loop
  with its own GitHub API rate-limit footprint to the same
  process makes "auth-helper is slow today" diagnoses harder.
- Industry-standard exporters are single-purpose. Mixing
  application logic with metric polling is the kind of decision
  that reads as expedient now and weird six months later.

### Option B — extend auth-helper with /metrics only (no runner state)

A middle ground: auth-helper exposes `/metrics` for its own
counters, and a separate exporter (this ADR's choice) handles
runner state. This is what we're doing — auth-helper *does* have
its own `/metrics` endpoint; the runner-state polling is just
out-of-process. Not really an alternative; both halves coexist.

### Option C — webhook receiver

GitHub sends webhooks on workflow events; we receive them, build a
real-time view, expose `/metrics`. Real-time but requires a
public-facing endpoint with HMAC verification, plus state
reconciliation if a webhook is missed. Rejected for Phase 7 (the
plan defers workflow execution metrics to Phase 7.x); polling is
sufficient for runner state visibility.

## References

- ADR-0009 — auth-helper source permissions (the App key bind-mount
  pattern this ADR reuses).
- ADR-0010 — substrate vs workload layering (why this ADR adds a
  substrate profile *and* a workload role).
- Phase 7 plan, "Decision 1: GitHub-side runner state — separate
  exporter or extend auth-helper?"
