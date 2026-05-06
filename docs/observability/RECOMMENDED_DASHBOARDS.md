# Suggested ci-fleet dashboards

Phase 7 doesn't ship Grafana dashboards (out of scope, ADR-0020).
This file lists the queries that should populate the dashboards
your team builds, so you don't have to reverse-engineer them from
the metric reference.

The starter dashboards in
[`observability/grafana/dashboards/`](../../observability/grafana/dashboards/)
predate Phase 7 and reference legacy metric names; treat them as
templates and update queries to the `ci_fleet_*` series below.

## Fleet health overview

A single-pane "is the fleet alive" dashboard. Six panels:

### 1. Online runners by class (stat)

```promql
count by (runner_class) (ci_fleet_runner_online == 1)
```

Visualization: stat, one tile per class. Threshold: red < expected
fleet size for that class.

### 2. Busy runners by class (stat)

```promql
count by (runner_class) (ci_fleet_runner_busy == 1)
```

Concurrent job execution. When this nears the online count for a
class, the queue is saturating.

### 3. Auth-helper request rate (timeseries)

```promql
sum by (result) (rate(ci_fleet_auth_helper_token_requests_total[5m]))
```

Two stacked series (success / error). Spikes around runner-fleet
re-deploys are normal; sustained error rate is not.

### 4. Auth-helper p50 / p95 latency (timeseries)

```promql
histogram_quantile(0.5,  sum by (le) (rate(ci_fleet_auth_helper_token_request_duration_seconds_bucket[5m])))
histogram_quantile(0.95, sum by (le) (rate(ci_fleet_auth_helper_token_request_duration_seconds_bucket[5m])))
```

A registration-token mint involves two GitHub API calls in the
worst case; expect p95 around 500ms-1s on a healthy fleet.

### 5. Cache request rate + active connections (timeseries)

```promql
rate(nginx_http_requests_total[5m])
nginx_connections_active
```

Two series, dual-axis. Spikes correlate with concurrent runner
boots (each runner pulls dependencies on first job).

### 6. Stale data indicator (stat)

```promql
time() - ci_fleet_runner_status_last_updated_timestamp_seconds
```

Visualization: stat, "seconds since last poll". Threshold: red >
60s. Should hover near 30s in steady state.

## Capacity planning

Per-runner and per-service utilization. One row per metric, panels
parameterized by `instance`.

### CPU per instance (timeseries)

```promql
100 * (1 - avg by (instance) (rate(node_cpu_seconds_total{job="ci-fleet-node",mode="idle"}[2m])))
```

Variable: `instance = label_values(node_cpu_seconds_total{job="ci-fleet-node"}, instance)`.

### Memory pressure per instance (timeseries)

```promql
100 * (1 - node_memory_MemAvailable_bytes{job="ci-fleet-node"} /
           node_memory_MemTotal_bytes{job="ci-fleet-node"})
```

### Disk free per instance (stat panel grid)

```promql
100 * node_filesystem_avail_bytes{job="ci-fleet-node",mountpoint="/"} /
       node_filesystem_size_bytes{job="ci-fleet-node",mountpoint="/"}
```

Repeat for `mountpoint="/var/cache/nginx"` (turbo-cache's
bind-mounted cache volume) — that one tells you whether to bump
`max_size` in nginx config.

### Network egress per instance (timeseries)

```promql
sum by (instance) (rate(node_network_transmit_bytes_total{device!~"lo",job="ci-fleet-node"}[2m]))
```

A heavy runner doing a `docker pull` can push tens of Mbit/s
through the cache LXC; runner-side this is usually local-bridge
traffic.

## Phase 8 readiness

These queries answer "should the autoscaler add or remove a runner
right now?" — they're not strictly Phase 7 panels, but the
monitoring team will want them in place when Phase 8 lands.

### Idle capacity per class

```promql
count by (runner_class) (ci_fleet_runner_online == 1 and ci_fleet_runner_busy == 0)
```

### Saturation ratio per class

```promql
count by (runner_class) (ci_fleet_runner_busy == 1)
  /
count by (runner_class) (ci_fleet_runner_online == 1)
```

A sustained value > 0.8 says the class is at capacity; a sustained
value < 0.2 says you're over-provisioned.

## Autoscaler (Phase 8b)

Once `autoscaler.yml` has been applied, the autoscaler's own metrics
become the primary source of truth for "is the loop working?" and
"how often are we scaling?" The runner-class queries above stay
useful for the human view; the panels below are the autoscaler-
internal view.

### 1. Current vs target light count (timeseries)

```promql
ci_fleet_autoscaler_current_light_count
ci_fleet_autoscaler_target_light_count
```

Two series on the same axis. They're equal in steady state; a gap
appears for the duration of an in-flight scale event and closes
when the new runner appears in the exporter snapshot.

### 2. Idle vs busy light count (timeseries)

```promql
ci_fleet_autoscaler_idle_light_count
ci_fleet_autoscaler_busy_light_count
```

Stack the two; the sum approximates `current_light_count`. Use the
ratio `busy / current` as a saturation indicator that bounces only
on actual workload (rather than runner-online state).

### 3. Scale events over time (bar chart)

```promql
sum by (action) (increase(ci_fleet_autoscaler_decisions_total[1h]))
```

Bar series per action (`scale_up`, `scale_down`, `no_change`,
`error`). A flat-line of `no_change` is the desired steady state.
Anything else is a signal worth correlating with workflow run
volume.

### 4. Scale subprocess success rate (stat)

```promql
sum(rate(ci_fleet_autoscaler_runner_creations_total{result="success"}[1h]))
  /
clamp_min(sum(rate(ci_fleet_autoscaler_runner_creations_total[1h])), 1e-9)
```

Mirror for deletions. The clamp avoids a divide-by-zero on a
quiet hour. Threshold: red < 0.95.

### 5. In-flight indicator (stat)

```promql
ci_fleet_autoscaler_in_flight_operation
```

Visualization: stat. Steady state is 0; a 1-second blip is
fine (an ansible-playbook ran). If the gauge stays at 1 for
> 5 minutes, the `CiFleetAutoscalerStuck` alert fires.

### 6. Time since last scale event (stat)

```promql
time() - ci_fleet_autoscaler_last_scale_event_timestamp_seconds
```

Long stretches (hours / days) without a scale event are normal
under steady load; this panel exists so when something goes weird
you can immediately see whether the autoscaler is even firing.

## Things this fleet cannot tell you (yet)

These are deliberate gaps in Phase 7; Phase 7.x or Phase 9 picks
them up. If you need them sooner, file an issue.

- **Per-cache-zone hit rate.** `nginx-prometheus-exporter` exposes
  fleet-wide nginx stats, not per-zone. A log-tailing exporter on
  the cache LXC's access log can derive `npm` / `pypi` / `docker`
  hit rates from `$upstream_cache_status`.
- **Per-workflow execution time / queue duration.** Requires either
  webhook ingestion or polling `/actions/runs`. Architecturally
  separable; deferred per the Phase 7 plan.
- **Per-job CPU / memory.** node_exporter is per-LXC, not per-job.
  Within an ephemeral runner the LXC is the job, so a per-LXC view
  is also a per-job view — but only because the runner is
  ephemeral. With non-ephemeral runners, this would require
  cgroups2 metrics from cAdvisor or similar.
