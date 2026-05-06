# github-runner-exporter

A small FastAPI service that polls GitHub's organization Actions runners
API and exposes Prometheus-format metrics describing each runner's
state. Phase 7 observability surface for the ci-fleet platform.

## Why a separate service

The state of a runner — registered, online, busy — lives in GitHub's
API, not on app-1. Some component has to poll the API and turn the
response into Prometheus metrics. The choice between extending
`auth-helper` and standing up a dedicated exporter is documented in
ADR-0019; this is the dedicated exporter.

## What it emits

All metrics are namespaced `ci_fleet_*` so they don't collide with
anything else in the eventual Prometheus scrape pool.

| Metric | Type | Labels | Semantics |
|--------|------|--------|-----------|
| `ci_fleet_runner_online` | gauge | `name`, `runner_class`, `labels` | 1 if the runner is online, 0 otherwise |
| `ci_fleet_runner_busy` | gauge | `name`, `runner_class`, `labels` | 1 if the runner is currently running a job |
| `ci_fleet_runner_status_last_updated_timestamp_seconds` | gauge | — | unix timestamp of the most recent successful poll |
| `ci_fleet_github_api_requests_total` | counter | `result` (`success` / `error`) | poll-loop request count |
| `ci_fleet_github_api_request_duration_seconds` | histogram | `result` | poll-loop request latency |

`runner_class` is derived from the runner's GitHub labels: `light` if
the labels include `light`, `heavy` if they include `heavy`, otherwise
`unknown`.

## Endpoints

| Path | Purpose |
|------|---------|
| `GET /metrics` | Prometheus exposition format. The scrape target. |
| `GET /healthz` | JSON liveness — returns whether the most recent poll succeeded and how stale the cache is. |

## Auth

Same GitHub App as `auth-helper`. The service mints its own
installation token (10-minute JWT, 1-hour installation token) on
demand. The App private key is bind-mounted from the host at
`/app/keys/gh-app.pem`; identical key, identical surface area as
`auth-helper`. App permissions required: `actions:read` (for the
runners list endpoint).

## Polling cadence

The service polls every 30s by default (configurable via
`POLL_INTERVAL_SECONDS`). At a fleet-app rate limit of 5000
requests/hour, 30s is well within budget — 120 calls/hour leaves
headroom for transient retries and the auth-helper's own usage.

## Failure semantics

A poll failure does not crash the service or return zero-valued
metrics. Instead:

- The most recent successful poll's data is held in memory and
  continues to drive `ci_fleet_runner_*`.
- `ci_fleet_runner_status_last_updated_timestamp_seconds` stops
  advancing, which Prometheus rules can alert on
  (`time() - ci_fleet_runner_status_last_updated_timestamp_seconds > 5m`).
- `ci_fleet_github_api_requests_total{result="error"}` increments.
- `/healthz` returns 200 with `last_poll_ok: false` so an external
  probe sees the degradation without taking the scrape down.

This is the standard "stale data is better than no data" exporter
pattern; alerting on freshness happens in Prometheus, not here.
