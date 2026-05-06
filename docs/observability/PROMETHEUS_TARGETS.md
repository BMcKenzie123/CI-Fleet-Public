# ci-fleet observability handoff

This document describes every Prometheus-format metrics endpoint
exposed by ci-fleet, the labels they emit, and recommended alerting
rules. The monitoring team integrates these into the existing
Prometheus + AlertManager + Grafana stack; **no ci-fleet code reads
from or configures the monitoring stack**. See ADR-0020 for the
handoff-only scope.

If something here is unclear when you sit down to integrate, file an
issue on `bmckenziedev/ci-fleet` — that's a doc bug on our side, not
a question for you to absorb.

## Endpoints

All endpoints expose Prometheus exposition format on plain HTTP.
None require authentication; reachability control is at the network
layer (`nftables` table on app-1, `lxdbr-ci`, `lxdbr-runners`, and
`lxdbr-bots` private bridges).

Phase 8a (ADR-0021) split the substrate into tenants. Every target
group in `file_sd_targets.json` carries a `tenant` label (`ci` or
`bots`); the tables below are grouped by tenant. Existing scrape
configurations keep working — `tenant` is additive — but
dashboards and alerts that need to split metrics across tenants
should filter on it.

### `tenant: ci`

| Service | URL | Recommended scrape interval | Notes |
|---------|-----|-----------------------------|-------|
| auth-helper | `http://10.50.0.5:8080/metrics` | 15s | FastAPI + `prometheus_client`. Same port as the registration-token API. |
| github-runner-exporter | `http://10.50.0.6:9200/metrics` | 30s | Polls GitHub Actions runners API every 30s; cache 30s. |
| turbo-cache (nginx) | `http://10.50.0.20:9113/metrics` | 15s | `nginx-prometheus-exporter` sidecar polling localhost stub_status. |
| ci-fleet-autoscaler | `http://127.0.0.1:9303/metrics` | 15s | Phase 8b. Host-level service (NOT in an LXC; ADR-0025). Listens on app-1's loopback only. |
| each runner / service LXC's `node_exporter` | `http://<lxc-bridge-ip>:9100/metrics` | 15s | Subnets `10.50.0.0/24` and `10.50.1.0/24`. See `file_sd_targets.json` for the current address list. |

### `tenant: bots`

The bots tenant is substrate-only at Phase 8a — actual bot software
(the TF2 trading agent) is deployed by the autobot-fork-of-fork
repo against the slots this substrate creates. ci-fleet's
observability scope here ends at `node_exporter` per bot LXC;
whatever metrics the bot software emits (and on what port) is the
autobot deployment's concern.

| Service | URL | Recommended scrape interval | Notes |
|---------|-----|-----------------------------|-------|
| each bot LXC's `node_exporter` | `http://<bot-lxc-ip>:9100/metrics` | 15s | Subnet `10.50.2.0/24`. See `file_sd_targets.json` for the current address list. |

All endpoints reachable from app-1's host network namespace only.
For Prometheus instances elsewhere, see "Network requirements"
below.

## Host metrics

ci-fleet does **not** deploy a host node_exporter on app-1. The
integration team's existing host monitoring stack already runs a
node_exporter on `app-1:9100` (a `bitnami/prom/node-exporter`
container with `/host/proc` + `/host/sys` mounts), and ci-fleet
deliberately stays out of that surface — installing a competing one
collides on `:9100` and bricks the role.

Add `app-1:9100` to your existing host-monitoring scrape config (not
to the ci-fleet scrape job) so host metrics keep flowing through the
stack that already owns them. ci-fleet's `file_sd_targets.json`
intentionally omits the host entry to avoid duplicate scraping.

If a future host genuinely needs ci-fleet to own host metrics, the
`node_exporter` role exposes a deliberate opt-in:
`node_exporter_install_on_host: true`. The default is `false`.

## Authentication

None. All endpoints live on private LXD bridges that are only
reachable from app-1; the existing nftables ruleset enforces that
runners cannot reach any of the metrics ports except for
auth-helper :8080 (which is on the runner→services allowlist for
the registration-token API and exposes /metrics on the same port).

## Metric reference

### `ci_fleet_runner_*` (github-runner-exporter)

| Metric | Type | Labels | Semantics |
|--------|------|--------|-----------|
| `ci_fleet_runner_online` | gauge | `name`, `runner_class`, `labels` | 1 if the runner is online, 0 otherwise |
| `ci_fleet_runner_busy` | gauge | `name`, `runner_class`, `labels` | 1 if the runner is currently running a job |
| `ci_fleet_runner_status_last_updated_timestamp_seconds` | gauge | — | unix ts of the most recent successful poll |
| `ci_fleet_github_api_requests_total` | counter | `result` | poll-loop request count |
| `ci_fleet_github_api_request_duration_seconds` | histogram | `result` | poll-loop request latency |

`runner_class` is `light` | `heavy` | `unknown`, derived from each
runner's GitHub labels. The full label list is also exposed
(comma-joined, sorted) in the `labels` label so you can filter by
custom labels without the cardinality cost of one series per label.

Phase 8 (autoscaling) will add and remove runners. Series for
removed runners stop emitting; queries that need a value through a
removal should use `last_over_time(...)`.

### `ci_fleet_autoscaler_*` (autoscaler, Phase 8b)

| Metric | Type | Labels | Semantics |
|--------|------|--------|-----------|
| `ci_fleet_autoscaler_decisions_total` | counter | `action`, `reason` | Decisions made by the loop. `action` ∈ {`no_change`, `scale_up`, `scale_down`, `error`}; `reason` is a stable enum. |
| `ci_fleet_autoscaler_runner_creations_total` | counter | `result` | Scale-up subprocess outcomes (`success` / `error`). |
| `ci_fleet_autoscaler_runner_deletions_total` | counter | `result` | Scale-down subprocess outcomes (`success` / `error`). |
| `ci_fleet_autoscaler_current_light_count` | gauge | — | Light runners observed in the latest poll. |
| `ci_fleet_autoscaler_target_light_count` | gauge | — | What the autoscaler thinks the count should be after the next action. |
| `ci_fleet_autoscaler_idle_light_count` | gauge | — | Online + non-busy light runners. |
| `ci_fleet_autoscaler_busy_light_count` | gauge | — | Busy light runners. |
| `ci_fleet_autoscaler_last_scale_event_timestamp_seconds` | gauge | — | Unix ts of the most recent successful scale event. |
| `ci_fleet_autoscaler_in_flight_operation` | gauge | — | 1 while a scale subprocess is running, 0 otherwise. |

Phase 8b explicitly only autoscales the *light* class; heavy stays
static (ADR-0024). All gauges and counters scope to light runners.

### `ci_fleet_auth_helper_*` (auth-helper)

| Metric | Type | Labels | Semantics |
|--------|------|--------|-----------|
| `ci_fleet_auth_helper_token_requests_total` | counter | `result` | `/registration-token` calls served |
| `ci_fleet_auth_helper_token_request_duration_seconds` | histogram | `result` | `/registration-token` latency |
| `ci_fleet_auth_helper_installation_token_refreshes_total` | counter | — | installation-token exchange round-trips |
| `ci_fleet_auth_helper_github_api_requests_total` | counter | `result` | GitHub API requests (any endpoint) |
| `ci_fleet_auth_helper_installation_token_expires_timestamp_seconds` | gauge | — | unix ts the cached installation token expires |

### `nginx_*` (turbo-cache)

Standard `nginx-prometheus-exporter` output. Key series:

- `nginx_connections_active`, `nginx_connections_reading`,
  `nginx_connections_writing`, `nginx_connections_waiting`
- `nginx_http_requests_total`

Per-zone cache hit-rate is **not** surfaced. `stub_status` doesn't
break down by `proxy_cache_path` zone, and Phase 7 ships without
that breakdown intentionally; Phase 7.x can add a log-tailing
exporter (parsing `$upstream_cache_status` from the access log) if
the monitoring team needs it.

### `node_*` (every LXC)

Standard `node_exporter` output, scraped from each LXC's bridge IP
on `:9100`. (Host-level `node_*` series come from the integration
team's existing host node_exporter on `app-1:9100`; see "Host
metrics" above.) Notable additions for this fleet:

- `node_filesystem_avail_bytes{mountpoint="/var/cache/nginx"}` on
  the turbo-cache LXC reflects the bind-mounted cache volume.
- `node_systemd_unit_state{name="github-runner.service",state="active"}`
  on each runner LXC reflects the ephemeral runner's lifecycle.

## Recommended alerts

See [RECOMMENDED_ALERTS.yml](RECOMMENDED_ALERTS.yml) — drop-in
Prometheus rules file with availability, saturation, and error-rate
alerts. Tune thresholds based on your AlertManager routing. Each
alert has a `runbook` annotation pointing at this repo's
`RUNBOOK.md`.

## Recommended dashboards

See [RECOMMENDED_DASHBOARDS.md](RECOMMENDED_DASHBOARDS.md) — PromQL
query suggestions per panel. Phase 7 explicitly does not ship
dashboards (that's the dashboard team's surface); the file gives
you a head start.

## Integration steps for the monitoring team

1. **Drop `file_sd_targets.json` into your file_sd directory**, e.g.
   `/etc/prometheus/ci-fleet/targets.json`. Re-applies of
   `observability.yml` regenerate this file in place; copy it
   forward via your existing config-pipe.
2. **Add `scrape_configs` entries** referencing the file:
   ```yaml
   scrape_configs:
     - job_name: ci-fleet
       file_sd_configs:
         - files:
             - /etc/prometheus/ci-fleet/targets.json
       relabel_configs:
         - source_labels: [__address__]
           target_label: instance
     - job_name: ci-fleet-node
       file_sd_configs:
         - files:
             - /etc/prometheus/ci-fleet/targets.json
       # The targets file separates services from node-exporters by
       # job; Prometheus scrapes whichever job matches each entry.
   ```
3. **Drop `RECOMMENDED_ALERTS.yml` into your rules directory.**
   Reload Prometheus (or wait for the polling reload).
4. **Verify Prometheus picks up the targets.** `/api/v1/targets`
   should list every entry from `file_sd_targets.json` within ~30s
   of the file being placed.
5. **(Optional) Build dashboards** from `RECOMMENDED_DASHBOARDS.md`
   hints. The `observability/grafana/dashboards/*.json` files in
   this repo are starter dashboards; treat them as templates, not
   authoritative.

## Network requirements

The Prometheus instance must be able to reach:

- `10.50.0.0/24` (ci tenant services bridge): auth-helper,
  github-runner-exporter, turbo-cache, and their respective
  node_exporters.
- `10.50.1.0/24` (ci tenant runners bridge): each runner LXC's
  node_exporter.
- `10.50.2.0/24` (bots tenant workload bridge): each bot LXC's
  node_exporter.
- `127.0.0.1:9303` on `app-1` (Phase 8b autoscaler).
  Host-loopback-only by design — see ADR-0025. From an off-host
  Prometheus, route this through the same ssh-tunnel / agent
  pattern as host metrics, or set up a per-host scrape job.

(Host metrics on `app-1:9100` are out of scope for ci-fleet — see
"Host metrics" above. Reachability for the integration team's
existing host node_exporter is their concern, not this scrape pool's.)

If Prometheus runs **on app-1**, no special networking is required
— all three substrate bridges are reachable from the host's network
namespace.

If Prometheus runs **elsewhere**, the integration team handles
tunneling. Two common shapes:

- **SSH tunnel + `extra_hosts`**: forward the relevant ports through
  app-1 and add static `extra_hosts` entries so Prometheus's
  scraping target names resolve.
- **Scraper agent on app-1**: run a small `prometheus-agent` (remote
  write) on app-1 and let it ship metrics to the central
  Prometheus. This is the cleanest pattern at scale; the agent
  inherits app-1's network reach.

Either is the integration team's call. Phase 7 leaves it open.

## Capacity considerations

Baseline scrape pool (Phase 8b — ci + bots tenants):

- 5 service exporters × ~50 metrics = ~250 series (tenant: ci, now
  including ci-fleet-autoscaler with ~10 gauges + counters)
- 8 ci-tenant node_exporters (3 services + 4 ci-light + 1 ci-heavy
  at default fleet size; host node_exporter is owned by the
  integration team's existing host monitoring) × ~100 metrics =
  ~800 series
- 6 bots-tenant node_exporters × ~100 metrics = ~600 series
  (tenant: bots)
- **Total baseline: ~1650 series.**

Phase 8b autoscaling can grow the light-runner count up to
`max_light` (default 8, configurable up to ~50 with current host
sizing). Each new runner LXC adds ~1500 node_exporter series, so
a fully scaled-up fleet at `max_light=50` is about an extra
~70k series above baseline. The integration team should size the
ci-fleet scrape pool with that headroom in mind. A runner that
disappears stops emitting series (Prometheus handles this; queries
that need a value through a removal should use `last_over_time`).

## Failure modes and debugging

### "I can't reach 10.50.0.X:Y from my Prometheus"

Likely cause: Prometheus is not on app-1, and the integration team's
network path doesn't reach the private LXD bridges. See "Network
requirements" above. Verifying the path:

```bash
# From the Prometheus host, attempt the scrape directly:
curl -v --max-time 5 http://10.50.0.5:8080/metrics
```

A timeout means the bridge isn't reachable; a `connection refused`
means the bridge is reachable but the service is down (less common
— `observability.yml`'s apply-time verification would have caught
that).

### "github-runner-exporter targets show no data"

Either:
- The exporter is up but `last_poll_ok` is false. Check
  `ci_fleet_runner_status_last_updated_timestamp_seconds` — if it's
  not advancing, the GitHub API is unreachable or the App
  permissions changed. Check `journalctl -u
  ci-fleet-github-runner-exporter` on app-1.
- The exporter is up and polling, but no runners are registered yet
  (cold-start). Wait one poll cycle (~30s) and refresh.

### "auth-helper /metrics returns 200 but counters are zero"

Expected on a freshly deployed fleet — counters move on actual
traffic. Trigger a `gh workflow run runner-fleet-stress.yml` to
generate registration-token requests, then re-scrape.

## Runbook

Day-2 operations for ci-fleet observability live alongside the rest
of ci-fleet ops in [RUNBOOK.md](../../RUNBOOK.md#observability) (the
"Observability operations" section).
