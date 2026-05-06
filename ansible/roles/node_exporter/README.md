# `node_exporter`

Installs Prometheus' [node_exporter](https://github.com/prometheus/node_exporter)
inside an LXC (or directly on the host) so the existing Prometheus
instance can scrape per-LXC and per-host CPU, memory, disk, and
network metrics.

## How it gets applied

The role is invoked once per target. Each workload role
(`github_app_auth`, `github_actions_exporter`, `turbo_cache`,
`github_runner`) calls `include_role: node_exporter` at the end of
its tasks with `node_exporter_target_container` set to the LXC it
just deployed. `observability.yml` calls the role one final time with
`node_exporter_target_container: "_host"` to install the exporter on
app-1 itself via apt.

## Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `node_exporter_target_container` | _required_ | LXC name to install into. The literal `_host` installs via apt on the local host instead. |
| `node_exporter_version` | `1.8.2` | Pinned release for the in-LXC binary install. |
| `node_exporter_arch` | `linux-amd64` | Tarball arch suffix. |
| `node_exporter_sha256` | _(see defaults)_ | SHA256 of the pinned tarball — verified before extraction. |
| `node_exporter_listen_addr` | `0.0.0.0` | Bind address. |
| `node_exporter_listen_port` | `9100` | Bind port. |

## Why two install paths

The host already runs Ubuntu with apt-managed `nftables`, `ufw`, and
`lxd`; layering apt's `prometheus-node-exporter` onto that surface is
less surprising than dropping a hand-managed binary. Inside LXCs we
control the userspace from scratch and the Ubuntu-repo package can
lag upstream — so we pin a known release and verify SHA256 to keep
all LXCs on the same exporter version regardless of base-image apt
contents.

## Network reachability

The exporter binds `0.0.0.0:9100` inside each LXC. Reachable from the
host (which is the scraper) but not from peer LXCs:

- Cross-bridge traffic (e.g. runner → services LXC's :9100) is dropped
  by `nftables`'s default-drop rule for traffic from the runners
  bridge that isn't on the services allowlist.
- Same-bridge traffic between LXCs on `lxdbr-runners` is L2-bridged
  and unfiltered (ADR-0014); it would expose a runner LXC's :9100 to
  another runner. Acceptable: peer-runner observability isn't a
  privilege escalation, and the runner-side blast radius is already
  the LXC.

## Dependencies

None. The role validates the LXC is exec-reachable and installs from
apt + the role's pinned tarball.
