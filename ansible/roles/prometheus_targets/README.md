# `prometheus_targets`

Generates `docs/observability/file_sd_targets.json` from inventory.
Phase 7 handoff artifact — the monitoring team copies this file into
the Prometheus instance's `file_sd_configs.files` location and the
ci-fleet targets show up automatically.

**This role does NOT configure any Prometheus instance.** That is
explicitly out of scope per ADR-0020. The role writes a JSON file
inside this repo; integration is the monitoring team's job.

## What gets emitted

A list of target groups, each with:

- `targets` — `host:port` strings (auth-helper, runner-exporter,
  turbo-cache nginx exporter, every node_exporter on every tenant's
  workload LXCs)
- `labels` — at minimum `job` (`ci-fleet` for service exporters,
  `ci-fleet-node` for node_exporter), `tenant` (`ci` or `bots`),
  plus a `service` / `ci_fleet_role` / `ci_fleet_group`
  discriminator

The `tenant` label was added in Phase 8a (ADR-0021); queries that
need to split metrics across tenants filter on it.

## Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `prometheus_targets_output_path` | `docs/observability/file_sd_targets.json` | File written. |
| `prometheus_targets_service_job` | `ci-fleet` | Job name for service exporters. |
| `prometheus_targets_node_job` | `ci-fleet-node` | Job name for node_exporters. |

## Tenant discovery

The role queries `lxc list --format=json` once per apply and matches
every container name against:

- `runners | map(name)` — ci-tenant runner LXCs (group: `runners`,
  tenant: `ci`)
- `bots    | map(name)` — bots-tenant LXCs (group: `bots`,
  tenant: `bots`)

LXCs that are declared in inventory but haven't booted yet (no eth0
IP) are silently dropped from the output; LXCs that exist on the
host but aren't in inventory are likewise ignored. The intersection
of "declared" and "running" is what gets scraped.

## Dependencies

None at the role level. The role queries `lxc list` to discover
DHCP IPs, so it must run on a host with `lxc` access — i.e. app-1.
