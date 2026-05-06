# Architecture

This document describes how the ci-fleet is laid out, how components talk to
each other, and the capacity model. For *why* things are the way they are,
see the ADRs in [docs/decisions/](docs/decisions/).

## Two-tier model: substrate vs. workload

The repo is laid out as two tiers:

- **Substrate** owns LXD-host primitives that workloads share: the LXD
  daemon, storage pools, bridges, profiles. Declared once in
  `ansible/inventory/production/group_vars/lxd_hosts/tenants.yml`,
  applied by `ansible/playbooks/lxd-substrate.yml`. Roles:
  `lxd_host`, `lxd_storage`, `lxd_bridge`, `lxd_profile`.
- **Workloads** are the things that *use* substrate. Auth-helper today
  (`github_app_auth`), runner LXCs in Phase 3, the bot fleet later, the
  `forecast.tf` deploy after that. Workload roles **consume** substrate
  primitives by name (`profiles: [default, auth-helper]`) and never
  redeclare them inline.

Why two tiers: the host is shared. The walled-garden container that
already runs on `app-1` for a different project, plus future tenants
(bot fleet, `forecast.tf`), all draw on the same substrate. Per-repo
LXD management drifts the moment a second tenant lands. Substrate as
code makes the bridge / profile / pool layer the same kind of artefact
as a piece of application code: declared, reviewed, tested, applied.

ADR-0008 covers the scope expansion ("CI runner platform" →
"infrastructure-as-code repo for app-1") and ADR-0010 covers the
substrate vs. workload split itself. The visual is in
[docs/diagrams/substrate-layering.mermaid](docs/diagrams/substrate-layering.mermaid).

## Tenants

Phase 8a (ADR-0021) added a tenant layer between the substrate and
the individual workloads. Substrate manages LXD bridges, profiles,
and nftables policy keyed by tenant; each tenant owns:

- a set of bridges (`role: services|workload`),
- a set of profiles,
- per-tenant isolation policy (CIDRs that workloads must not reach;
  in-tenant services allowlist),
- an instance list (`runners`, `bots`, …) consumed by a per-tenant
  playbook.

Two tenants today:

| Tenant | Bridges                       | Subnets                         | Workload                                          |
|--------|-------------------------------|---------------------------------|---------------------------------------------------|
| `ci`   | `lxdbr-ci`, `lxdbr-runners`   | `10.50.0.0/24`, `10.50.1.0/24`  | GitHub Actions runners + auth-helper + turbo-cache + runner-exporter |
| `bots` | `lxdbr-bots`                  | `10.50.2.0/24`                  | TF2 trading bot LXC slots (substrate-only; bot software deployed by autobot-fork-of-fork) |

The `nftables` role iterates `tenants` and emits both per-tenant
in-tenant policy (drop isolated CIDRs, accept allowlist, drop
catch-all to in-tenant services bridge) and a cross-tenant default-
deny matrix (one drop rule per (src_bridge, dst_bridge) pair across
tenants). Adding a tenant is an inventory-only edit; cross-tenant
isolation is automatic.

## Components

```
┌──────────────────────────────────── app-1 (i9-9900K, 128 GB) ──────────┐
│                                                                         │
│  ┌──────────────┐         ┌─────────────────────┐                       │
│  │ GitHub App   │         │  auth-helper LXC    │                       │
│  │ ci-fleet-mgr │ ◄─JWT── │  (only holds App    │                       │
│  │              │         │   private key)      │                       │
│  │ org perms:   │ ──tok─► │  HTTP :8080         │                       │
│  │  - runners   │         └─────────┬───────────┘                       │
│  │  - actions   │                   │ registration token (60s TTL)      │
│  └──────────────┘                   ▼                                   │
│                          ┌──────────────────────┐                       │
│                          │ runner LXC (ephemeral)│  …×N                 │
│                          │  ci-light | ci-heavy │                       │
│                          │  registers, runs 1   │                       │
│                          │  job, exits          │                       │
│                          └──────────┬───────────┘                       │
│                                     │                                   │
│                          ┌──────────▼───────────┐                       │
│                          │ turbo-cache LXC      │                       │
│                          │  Turborepo remote    │                       │
│                          │  cache, :3000        │                       │
│                          └──────────────────────┘                       │
│                                                                         │
│  ┌────────────────────────── lxdbr-ci (10.50.0.0/24) ─────────────────┐ │
│  │  Isolated bridge. Egress to internet allowed (NAT). Egress to prod │ │
│  │  network and host management IPs DROPPED by nftables.              │ │
│  └────────────────────────────────────────────────────────────────────┘ │
│                                                                         │
│  Existing on host: Prometheus, Grafana :3002, Loki/Wazuh (logs).       │
│  Scrapes: node_exporter on each runner, github_actions_exporter.       │
└─────────────────────────────────────────────────────────────────────────┘
```

See also: [docs/diagrams/network-substrate.mermaid](docs/diagrams/network-substrate.mermaid)
for the network-segmentation view and
[docs/diagrams/substrate-layering.mermaid](docs/diagrams/substrate-layering.mermaid)
for the substrate vs. workload split.

## Auth flow

1. **Startup:** Each runner container boots. Its systemd unit calls
   `POST http://10.50.0.5:8080/registration-token` (auth-helper).
2. **Mint:** Auth-helper signs a short JWT (10-minute exp) with the GitHub
   App private key, exchanges it at GitHub for an installation access token
   (≤ 1 hour TTL), then exchanges that for a *runner registration token*
   (60-second TTL).
3. **Register:** Runner calls `config.sh` with `--url`, `--token`,
   `--ephemeral`, `--runnergroup`, and class labels. Token expires almost
   immediately — that's fine, it's only needed to register.
4. **Run one job:** Runner picks up a job matching its labels, runs it,
   exits 0.
5. **systemd restarts** the unit. GOTO 1.

The App private key never leaves the auth-helper container. Runners only
ever see ephemeral registration tokens. See
[docs/diagrams/auth-flow.md](docs/diagrams/auth-flow.md) for the
sequence diagram, and ADR-0005 for the rationale.

## Network

- **`lxdbr-ci`**: bridge for runner + auth-helper + turbo-cache containers.
  Subnet `10.50.0.0/24`.
- **Reserved IPs:** `10.50.0.5` auth-helper, `10.50.0.20` turbo-cache.
  Runners get `10.50.0.100+`.
- **nftables on the host** (see `ansible/roles/nftables/`) enforces:
  - `lxdbr-ci → 10.0.0.2:5432` (prod Postgres): **drop**
  - `lxdbr-ci → 10.0.0.0/24` (rest of prod): **drop**
  - `lxdbr-ci → host management IPs`: **drop**
  - `lxdbr-ci → 10.50.0.5:8080`: allow (auth-helper)
  - `lxdbr-ci → 10.50.0.20:3000`: allow (turbo-cache)
  - `lxdbr-ci → internet (NAT)`: allow

A `scripts/verify-isolation.sh` runs from inside a runner and asserts the
expected allow/deny matrix; it lives in the repo and can be invoked from CI
once Phase 4 lands.

See [docs/diagrams/network-substrate.mermaid](docs/diagrams/network-substrate.mermaid)
and ADR-0003.

## Runner lifecycle

Runners are **ephemeral**: each container registers with `--ephemeral`,
GitHub assigns one job to it, and it deregisters automatically on exit. The
LXD container itself is also recycled — systemd's `ExecStopPost` calls
`scripts/recycle.sh` which destroys the container's writable layer and the
`lxd_container` role re-creates from the profile on next start.

Net effect: **no state survives a job.** No leaked secrets in the workspace,
no test pollution, no slow-leak disk usage.

ADR-0002 covers the trade-off (registration cost on every job, ~3-5s).

## Capacity model

Host: i9-9900K, 8C/16T, 128 GB RAM.

| Resource | Committed (default fleet) | Available | Headroom               |
|----------|---------------------------|-----------|------------------------|
| vCPU     | 16 (4×2 light + 2×4 heavy)| 16 (HT)   | 0 — overcommitted by  |
|          |                           |           | design (CI is bursty)  |
| RAM      | 32 GB                     | 128 GB    | 96 GB                  |
| Disk     | ~160 GB ephemeral peak    | TBD       | sized in Phase 0       |

Memory is well within bounds. CPU overcommit is intentional: CI workloads
spend significant time on I/O (clones, image pulls, network), so wall-clock
contention is rarely 1:1 with vCPU sum. If Grafana shows sustained CPU
saturation under realistic load, the fleet is dialed back: drop one
`ci-light`, or pin heavy runners to specific cores.

## Observability

- **node_exporter** runs in each runner container and in auth-helper /
  turbo-cache. Exposes per-container CPU, RAM, disk, network.
- **github_actions_exporter** (e.g., `spendesk/github-actions-exporter`)
  exposes queue depth per label, in-progress jobs, registered runner count,
  workflow durations.
- **Prometheus** (existing on `app-1`) scrapes both. New scrape configs in
  `observability/prometheus/scrape-configs.yml`.
- **Grafana** (existing on `app-1:3002`) loads two new dashboards:
  - `ci-fleet-overview.json`: queue depth, jobs per minute, runner counts.
  - `ci-fleet-runners.json`: per-runner CPU/RAM/disk, job duration histograms.

Both dashboards are committed as JSON in `observability/grafana/dashboards/`
and provisioned via Grafana's file provisioner.

### Alerts

Driven by Grafana alerting (or Alertmanager if present):

- Runner pool size below expected for > 5 min.
- Job queue depth > 5 for > 10 min (under-provisioned).
- `auth-helper` down.
- `turbo-cache` down.

## Failure modes & blast radius

| Failure                  | Impact                                          | Recovery                                           |
|--------------------------|-------------------------------------------------|----------------------------------------------------|
| One runner crashes mid-job | Job re-queued by GitHub; systemd restarts unit| Automatic; no operator action.                     |
| auth-helper down         | Runners cannot register; fleet drains to zero. | systemd restart; alert fires; key rotation safe.   |
| turbo-cache down         | Builds slower (cache miss), but still succeed. | systemd restart; alert fires.                      |
| App private key compromised | Attacker can mint runner reg tokens for org.| Rotate via `scripts/rotate-app-key.sh` (ADR-0005). |
| Host (`app-1`) down      | Entire fleet down; jobs queue indefinitely.    | Out of scope for v1; covered by host-level HA plans elsewhere. |

## Out of scope (v1)

- Multi-host runners / autoscaling.
- Windows / macOS runners.
- Per-job ephemeral VMs (containers are sufficient given the threat model).
- Runner image baking pipeline (cloud-init at boot is fine for now; revisit
  if cold-start time becomes a complaint).
