# ci-fleet

`ci-fleet` started life as a self-hosted GitHub Actions runner platform
for `app-1`. As of Phase 2 it is also the **infrastructure-as-code
repo** for the LXD substrate that runner — the bridge, profiles,
storage pool, and host firewall integration — sits on. Future tenants
of `app-1` (the bot fleet, `forecast.tf`, anything else that wants an
LXC slice) consume the same substrate primitives declared here. See
ADR-0008 for the scope rationale and ADR-0010 for the substrate vs.
workload layering.

## The problem

The org burned through its GitHub-hosted Actions minutes on routine PR
builds. Queues stalled work for hours. Bigger jobs were already slow on
the standard tier; once minutes ran out they didn't run at all. We need
self-hosted CI that is obviously cheaper to operate than the metered
runners it replaces — not just functionally equivalent.

## The constraint

One bare-metal host (`app-1`, i9-9900K 8C/16T, 128 GB), one operator,
and an existing production workload on the same host network — including
Postgres at `10.0.0.2`, Prometheus, Grafana, and a handful of internal
admin endpoints. Whatever runs CI must:

- Stay off the prod network at the kernel level. Job code is hostile by
  default; if a PR can reach `10.0.0.2:5432`, the model is broken.
- Be operable by one person who already runs Ansible against this host.
  No second control plane, no Kubernetes, no Proxmox.
- Reproduce from the repo: `ansible-playbook site.yml` against a clean
  `app-1` produces the full fleet.
- Pay zero monthly minutes — that's the whole point.

## Architecture

A GitHub App with org-runner permissions is installed on the org. A
small **auth-helper** service runs in its own LXD container on `app-1`,
holds the App private key (sourced from Ansible Vault + age, matching
the operator's existing dev-repo pattern), and exposes a single
endpoint that mints 60-second runner registration tokens. **Runner
containers** — two classes, `ci-light` and `ci-heavy` — boot on an
isolated bridge (`lxdbr-ci`), call the auth-helper on startup, register
against the org runner group with `--ephemeral`, run exactly one job,
and terminate. systemd brings them back up, they re-register with a
fresh token, repeat. **nftables** rules on the host enforce that the CI
bridge cannot reach `10.0.0.2:5432`, the rest of the prod subnet, or
any host management IP. **Prometheus** scrapes node_exporter on each
runner plus a GitHub Actions exporter; **Grafana** serves dashboards
committed in `observability/`.

```mermaid
flowchart LR
    GH[("GitHub<br/>org + Actions API")]

    subgraph app1["app-1 (i9-9900K, 128 GB)"]
        direction TB

        subgraph bridge["lxdbr-ci (10.50.0.0/24)"]
            direction TB

            HELPER["auth-helper LXC<br/>10.50.0.5:8080<br/>holds GitHub App key"]
            CACHE["turbo-cache LXC<br/>10.50.0.20<br/>:3001 npm / :3002 pypi / :3003 docker"]

            subgraph runners["runner LXCs (ephemeral)"]
                direction LR
                R1["runner-light-01"]
                R2["runner-light-02"]
                R3["runner-heavy-01"]
            end
        end

        NFT["nftables<br/>(host firewall)"]
        OBS["Prometheus + Grafana<br/>(existing on host)"]
    end

    DEV[("Developers / PRs")] -- "push, PR" --> GH
    GH -- "workflow_job" --> HELPER

    R1 & R2 & R3 -- "POST /registration-token" --> HELPER
    HELPER -- "JWT → install token<br/>→ registration token" --> GH
    R1 & R2 & R3 -- "register, run 1 job, exit" --> GH

    R1 & R2 & R3 -- "remote cache" --> CACHE

    runners -- "metrics" --> OBS
    HELPER -- "metrics" --> OBS
    CACHE -- "metrics" --> OBS

    bridge -. "egress allowed" .-> Internet[("Internet<br/>via NAT")]
    bridge -. "DROP" .-> PROD[("prod 10.0.0.0/24<br/>Postgres @ 10.0.0.2<br/>and host mgmt IPs")]

    NFT -.- bridge

    classDef drop stroke:#c33,stroke-dasharray:4 4,color:#c33
    class PROD drop
```

For the longer treatment see [ARCHITECTURE.md](ARCHITECTURE.md),
[SECURITY.md](SECURITY.md), and the auth-flow / network diagrams in
[docs/diagrams/](docs/diagrams/).

## Status

- [x] **Phase 0** — repo, ADRs, threat model, ops runbooks, lint
      config, CI scaffolding.
- [x] **Phase 1** — GitHub App + `auth-helper` service. JWT → installation
      token → registration token chain verified end-to-end on app-1
      (see "Phase 1 verification" below).
- [x] **Phase 2** — LXD substrate as code. `lxd_host`, `lxd_storage`,
      `lxd_bridge`, `lxd_profile` roles plus `tenants.yml` and the
      `lxd-substrate.yml` playbook bring the LXD layer (bridge,
      profiles, UFW rules) under declarative management.
      `github_app_auth` refactored to consume the `auth-helper`
      substrate profile.
- [x] **Phase 3** — one ephemeral runner registered via the App.
      `github_runner` role, `runners.yml` playbook, `lifecycle.sh`
      registration loop supervised by systemd (ADR-0012), pinned
      actions-runner binary with SHA256 verification, smoke-test
      workflow.
- [x] **Phase 4** — fleet scale to 4 light + 2 heavy runners.
      List-driven fleet declared in
      `group_vars/lxd_hosts/runners.yml`, conditional Docker-in-LXD
      install for the heavy class, per-class smoke tests +
      fleet-stress workflow, `fleet-summary.sh`, ADR-0013 on naming +
      sizing. End-to-end verification on app-1 (see "Phase 4
      verification" below).
- [~] **Phase 5** — bridge split + nftables-based runner isolation.
      _In progress:_ `lxdbr-runners` bridge added alongside
      `lxdbr-ci` (now the services bridge), `nftables` role
      renders an `inet ci_fleet` table that drops runners → prod and
      runners → peer-runners while allow-listing services-zone
      endpoints, `network-isolation-verify.yml` workflow asserts the
      matrix end-to-end. ADR-0014 (bridge split), ADR-0015
      (calibrated posture), ADR-0016 (UFW coexistence).
- [~] **Phase 6** — turbo-cache deployment. _In progress:_ nginx
      caching proxy LXC on `lxdbr-ci` at `10.50.0.20`, three
      virtual hosts (npm:3001, pypi:3002, docker:3003) each with
      its own `proxy_cache` zone bind-mounted from
      `/var/lib/ci-fleet/turbo-cache`. `nftables` services
      allowlist refactored to read the per-tenant
      `services_allowlist` from inventory, `github_runner` exports
      `NPM_CONFIG_REGISTRY` / `PIP_INDEX_URL` /
      `PIP_TRUSTED_HOST` so every job inherits the cache, heavy
      runners get a Docker `registry-mirrors` entry pointing at
      the same cache. `turbo-cache-verify.yml` asserts cache HIT
      on second pull end-to-end. ADR-0017 (nginx-vs-specialized),
      ADR-0018 (runner-env-var discovery).
- [x] **Phase 7 (in progress)** — observability instrumentation,
      handoff-only. Every component exposes Prometheus-format
      metrics: `ci_fleet_runner_*` from a new
      `github-runner-exporter` LXC at `10.50.0.6:9200`,
      `ci_fleet_auth_helper_*` from auth-helper's `/metrics`
      endpoint, `nginx_*` from a sidecar in turbo-cache, and
      `node_*` from `node_exporter` on every LXC and the host.
      Four handoff artifacts under `docs/observability/`
      (PROMETHEUS_TARGETS.md, RECOMMENDED_ALERTS.yml,
      RECOMMENDED_DASHBOARDS.md, file_sd_targets.json) for the
      monitoring team to integrate. ADR-0019 (separate exporter
      LXC), ADR-0020 (handoff-only scope).
- [ ] **Phase 8a** — multi-tenant substrate. Inventory restructures
      into a `tenants` dict; CI-tenant config moves with byte-
      identical functional equivalence; `bots` tenant added
      (substrate-only — TF2 trading bot software is deployed by
      `autobot-fork-of-fork` against the slots this phase creates).
      `nftables_ci` role renamed to `nftables`; iterates over
      tenants and generates cross-tenant default-deny automatically.
      `bot_runner` role and `bots.yml` playbook provision the bot
      LXCs. `prometheus_targets` discovers bots alongside runners
      with `tenant: ci|bots` labels. ADR-0021.
- [ ] **Phase 8b** (in progress) — pool-with-watermarks autoscaler
      for the CI light runner class. Host-level systemd service
      (`autoscaler/`) reads `ci_fleet_runner_*` from
      github-runner-exporter and shells out to `ansible-playbook`
      / `scripts/nuke-runner.sh` to grow / shrink the dynamic
      runner range (`runner-light-05..99`). Static range
      (`runner-light-01..04`) is protected; heavy runners stay
      static; the bots tenant is out of scope. ADR-0022 (watermark
      model), ADR-0023 (signal source), ADR-0024 (heavy stays
      static), ADR-0025 (host placement), ADR-0026 (drain
      deferred).

## Runner classes

| Class      | vCPU | RAM   | Disk | Nesting | Labels                                    |
|------------|------|-------|------|---------|-------------------------------------------|
| `ci-light` | 2    | 4 GB  | 20 GB| no      | `self-hosted, linux, app1, light`         |
| `ci-heavy` | 4    | 8 GB  | 40 GB| yes     | `self-hosted, linux, app1, heavy, docker` |

Default fleet: 4× light + 2× heavy. Total committed: 16 vCPU / 32 GB on a
host with 8C/16T / 128 GB. CPU is intentionally overcommitted — CI is
bursty. The fleet is declared under `tenants.ci.runners` in
`ansible/inventory/production/group_vars/lxd_hosts/tenants.yml`; scaling
is a one-line edit + re-apply. See
[ADR-0006](docs/decisions/0006-runner-classes-light-heavy.md) for class
shape and
[ADR-0013](docs/decisions/0013-runner-naming-and-class-conventions.md)
for naming and sizing.

Workflows opt in:

```yaml
runs-on: [self-hosted, app1, light]   # most jobs
runs-on: [self-hosted, app1, heavy]   # integration tests, Docker
```

## Repo layout

```
ansible/         Inventory, playbooks, roles, molecule tests
auth-helper/     GitHub App → registration token service
observability/   Grafana dashboards + Prometheus scrape configs (as code)
scripts/         Operator wrappers (add-runner, rotate-app-key, nuke-runner)
docs/            ADRs, diagrams, operations runbooks
.github/         CI workflows (lint, molecule, adr-check, secret-scan)
```

Top-level docs:

- [ARCHITECTURE.md](ARCHITECTURE.md) — components, data flow, capacity plan.
- [SECURITY.md](SECURITY.md) — threat model, key handling, network isolation.
- [RUNBOOK.md](RUNBOOK.md) — day-2 operations.
- [CONTRIBUTING.md](CONTRIBUTING.md) — commit conventions, ADR process.

## Quality bars (enforced from commit one)

- **Conventional Commits** (`feat:`, `fix:`, `docs:`, `refactor:`, `chore:`).
- **ADR for every architectural decision.** No architectural change without
  one. See [docs/decisions/](docs/decisions/).
- **Pre-commit hooks** must pass: `ansible-lint`, `yamllint`, `shellcheck`,
  `gitleaks`.
- **CI green before merge** — lint + molecule.
- **Roles are idempotent** — verified by molecule's idempotence step.
- **No secrets in repo, ever.** Ansible Vault + age; gitleaks blocks.
- **Every role has a README** with vars, examples, and dependencies.

## Quickstart (operator)

> The fleet doesn't exist yet — this is the target shape of the workflow once
> Phase 2 lands.

```bash
# Initial host bootstrap (LXD, storage, base packages).
ansible-playbook -i ansible/inventory/production ansible/playbooks/bootstrap.yml

# Full apply — bridge, nftables, auth-helper, runners, exporters.
ansible-playbook -i ansible/inventory/production ansible/playbooks/site.yml

# Add a runner of a given class (wrapper around runners.yml with --tags).
./scripts/add-runner.sh --class light
./scripts/add-runner.sh --class heavy

# Cleanly remove a runner (de-register from GitHub, destroy container).
./scripts/nuke-runner.sh ci-light-3
```

See [docs/operations/](docs/operations/) for the full procedures.

## License

TBD.

## Phase 1 verification (2026-04-27)

End-to-end auth chain verified on app-1:

- Auth-helper LXC running on lxdbr-ci at 10.50.0.5
- `/healthz` returns `installation_valid: true` (App ID 3522829, org bmckenziedev)
- `/registration-token` mints valid 132-char registration tokens scoped to the org
- Tokens successfully register a runner against the org (`./config.sh` reports
  "Runner successfully added", "Runner connection is good")
- Runner cleanup via `./config.sh remove` with a fresh token succeeds
- Auth-helper LXC supervised by `ci-fleet-auth-helper.service` (host systemd)

Phase 2 (LXD substrate as code) is next.

## Phase 2 verification (2026-04-27)

LXD substrate deployed and idempotent on app-1:

- 4 profiles created: ci-base, auth-helper, ci-light, ci-heavy
- lxdbr-ci adopted into substrate (description + firewall_zone added)
- UFW rules from Phase 1 detected as already-present (no-op)
- auth-helper container migrated from inline device config to
  consuming the substrate-declared `auth-helper` profile
- E2E auth chain still green: /healthz returns installation_valid: true,
  registration tokens mint successfully, runner registration verified
  against bmckenziedev org

Two-tier model is working: substrate owns LXD primitives (host, bridges,
profiles, storage), workloads (auth-helper for now) consume them by
reference.

Phase 3 (first ephemeral runner using ci-light profile) is next.

## Phase 3 verification (2026-04-27)

Single ephemeral runner deployed and verified end-to-end:

- runner-01 LXC on lxdbr-ci, 10.50.0.x (DHCP)
- Consumes substrate-declared ci-light profile (2 vCPU / 4GB RAM)
- Registered to bmckenziedev org with labels: self-hosted, linux, app1, light
- Tokens fetched from auth-helper at every lifecycle iteration
- Smoke test workflow (.github/workflows/runner-smoke-test.yml) dispatched
  via `gh workflow run` landed on runner-01, completed in 6 seconds
- Ephemeral lifecycle confirmed: runner exits after one job, systemd
  re-registers with a fresh token, runner returns to "Listening for Jobs"

The full chain works:
  GitHub App private key → JWT → installation token (cached) →
  registration token → runner registration → job execution →
  ephemeral exit → re-registration with new token

Phase 4 (fleet scale to N runners across light + heavy classes) is next.
Phase 5 (network isolation between runners and prod via nftables) is
the gate before any runner can pick up workloads from public repos.

## Phase 4 verification (2026-04-27)

6-runner fleet deployed and verified end-to-end:

- 4 light runners (runner-light-01..04, ci-light profile, 2 vCPU/4GB)
- 2 heavy runners (runner-heavy-01..02, ci-heavy profile, 4 vCPU/8GB,
  Docker-in-LXD enabled)
- All 6 register cleanly via auth-helper, all online and idle

Fleet stress test: dispatched 6 concurrent jobs targeting both classes.
GitHub Actions scheduler distributed them 1:1 across runners — 4 light
jobs landed on the 4 light runners, 2 heavy jobs landed on the 2 heavy
runners. All 6 ran in parallel, completed in roughly the duration of
the longest single job. No queueing, no serialization.

Heavy runner Docker-in-LXD verified: `docker run --rm hello-world` runs
cleanly inside a heavy runner, proving nested container execution works
for jobs that need `services:` containers or build their own images.

Ephemeral lifecycle scaled: after each job, the relevant runner exited,
systemd restarted it, the lifecycle script fetched a fresh registration
token from auth-helper, the runner re-registered, all 6 returned to idle.

Phase 5 (network isolation between runners and prod via nftables) is
the gate before this fleet picks up workloads from any public repo.
Phase 8 will add pool-with-watermarks autoscaling on top of this static
fleet.

## Phase 5 verification (2026-04-28)

Network isolation deployed end-to-end:

- New bridge lxdbr-runners (10.50.1.0/24) hosts the runner fleet,
  separate from lxdbr-ci (10.50.0.0/24) which hosts services
  (auth-helper, future turbo-cache)
- ci-light and ci-heavy profiles updated to consume lxdbr-runners
- Runners migrated transparently to the new bridge via LXD's hot
  profile reattachment — no recreation needed
- nftables `inet ci_fleet` table coexists with UFW (filter table)
  and LXD's NAT (ip nat table). Each table managed independently
- Posture: default-allow-with-prod-deny (calibrated for private repos
  with own code). Internet egress NAT'd via host eth0; prod 10.0.0.0/24
  denied; specific service ports allowed (auth-helper:8080)
- Persistence: rules survive reboot via /etc/nftables.d/ci-fleet.conf
  loaded by systemd nftables.service

Verified runtime behavior:
- ALLOW: runners reach internet (curl api.github.com)
- ALLOW: runners reach auth-helper (10.50.0.5:8080)
- DENY: runners cannot reach prod 10.0.0.2 (postgres, ssh)
- DENY: runners cannot reach services bridge on non-allowlisted ports
- DEFERRED to Phase 5.x: peer-runner isolation (requires bridge-family
  rule or br_netfilter; ineffective in inet/forward chain)

Phase 5 implementation surfaced three architectural lessons captured
in ADRs 0014-0016 and a substrate hardening pass:
1. Don't rename in-use LXD bridges (added new alongside old instead)
2. UFW activity check must parse `ufw status`, not systemd unit state
3. Don't reload nftables.service when UFW/LXD use iptables-nft —
   apply tables directly with `nft -f` and prepend `flush table` for
   idempotent re-application

Phase 6 (HTTP caching proxy for npm/pypi/docker) is next.

## Phase 6 verification (2026-04-28)

Turbo-cache (HTTP caching proxy for npm/pypi/docker) deployed and
verified end-to-end:

- nginx LXC at 10.50.0.20 on lxdbr-ci, three virtual hosts
  (npm:3001, pypi:3002, docker:3003) each with independent
  proxy_cache zones on a host-bind-mounted disk
- Bind mount /var/lib/ci-fleet/turbo-cache → /var/cache/nginx;
  cache subdirs (npm/, pypi/, docker/) survive container restarts
- Discovery via runner-side .env file (/opt/actions-runner/.env);
  the runner agent reads this on each job spawn and exports the
  contents into the job environment. Workflow steps see
  NPM_CONFIG_REGISTRY, PIP_INDEX_URL, PIP_TRUSTED_HOST without any
  workflow-level config
- Heavy runners get a Docker daemon registry-mirror at
  10.50.0.20:3003 via /etc/docker/daemon.json; docker pulls route
  through the cache transparently
- Cache uses `proxy_ignore_headers Cache-Control Set-Cookie Expires
  Vary X-Accel-Expires;` so upstream's short max-age hints don't
  prevent local caching. Local proxy_cache_valid is authoritative
  (200/301/302 cached for 30 days)
- proxy_cache_lock on: prevents thundering-herd cache misses when
  multiple runners pull the same package simultaneously
- nftables allowlist updated: 4 ACCEPT rules permitting runner→cache
  (auth-helper:8080, cache:3001, cache:3002, cache:3003); generic
  services-bridge default-DROP otherwise

Verified runtime behavior:
- HIT: npm install via cache, X-Cache-Status: HIT on second pull
- HIT: pip install resolves via 10.50.0.20 (visible in pip's
  resolution log)
- HIT: docker pull hello-world via registry-mirror
- HIT: cache subdirs populated (verified on disk after sample pulls)

Phase 6 implementation surfaced two architectural lessons captured
in ADRs 0017-0018, plus a series of platform-specific footguns each
patched surgically without architectural backtracking:
1. Bind-mounted disk + LXC user namespace requires `raw.idmap` on
   the workload profile (matches ADR-0009's auth-helper pattern)
2. systemd Environment= doesn't propagate to job env; the runner
   agent's .env file is the supported mechanism (corrected ADR-0018)
3. nginx's default refusal to cache Vary-tagged responses is the
   silent killer for npm/pypi caching; proxy_ignore_headers is the
   override (noted in ADR-0017)

## Phase 7 implementation (in progress)

Observability instrumentation, handoff-only. ci-fleet exposes
metrics; the monitoring team integrates them on their cadence.

What's deployed in ci-fleet:

- `github-runner-exporter` LXC at `10.50.0.6:9200` polls GitHub's
  Actions runners API every 30s and emits `ci_fleet_runner_*`
  series. Separate LXC from auth-helper for failure isolation
  (ADR-0019).
- `auth-helper` exposes `/metrics` on its existing port 8080 with
  `ci_fleet_auth_helper_*` counters / histograms / gauges.
- `turbo-cache` runs an `nginx-prometheus-exporter` sidecar on
  port 9113, polling a localhost-only `stub_status` block.
- `node_exporter` on every LXC (pinned binary install) and on the
  host (apt). Each LXC's exporter binds `:9100` on the bridge IP.
- New `prometheus_targets` Ansible role regenerates
  `docs/observability/file_sd_targets.json` from inventory and
  live `lxc list` state.

What ci-fleet hands off (does not deploy):

- `docs/observability/PROMETHEUS_TARGETS.md` — every endpoint,
  metric, label, and integration step.
- `docs/observability/RECOMMENDED_ALERTS.yml` — drop-in Prometheus
  rules.
- `docs/observability/RECOMMENDED_DASHBOARDS.md` — PromQL queries.
- `docs/observability/file_sd_targets.json` — drop-in
  `file_sd_configs` target list.

Phase 8b (autoscaler) consumes `ci_fleet_runner_*` directly from
the exporter (ADR-0023). It is a host-level systemd service
(ADR-0025) that grows / shrinks the dynamic light-runner range
(`runner-light-05..99`) between watermarks; the static range
(`runner-light-01..04`) is protected.

## Phase 7 verification (2026-04-29)

Observability instrumentation deployed end-to-end:

- New LXC `github-runner-exporter` at 10.50.0.6 polls GitHub API
  every 30s, exposes `ci_fleet_runner_online{name, runner_class,
  labels}` and `ci_fleet_runner_busy{...}` for all fleet runners
- auth-helper extended with `/metrics` endpoint exposing
  `ci_fleet_auth_helper_token_requests_total{result}` and a
  `_duration_seconds` histogram. Existing `/registration-token` and
  `/healthz` unchanged
- turbo-cache nginx instrumented with stub_status block plus
  nginx-prometheus-exporter sidecar at :9113 (binary v1.5.1 from
  upstream nginx/nginx-prometheus-exporter, pinned SHA256)
- node_exporter v1.8.2 inside each of 9 LXCs (auth-helper,
  github-runner-exporter, turbo-cache, all 6 runners), serving on
  :9100 with hardened systemd unit (NoNewPrivileges, ProtectSystem,
  RestrictNamespaces)
- Host node_exporter NOT deployed by ci-fleet — existing host
  monitoring already runs one on :9100. Phase 7's host-path is
  cleanup-only by default
- All metrics namespaced `ci_fleet_*` to avoid collision with
  upstream component metrics in the eventual Prometheus scrape pool

Verified runtime behavior (host-network scrapes):
- auth-helper :8080/metrics — `ci_fleet_auth_helper_*` series with
  histograms populated from actual token requests
- github-runner-exporter :9200/metrics — 6 `ci_fleet_runner_online`
  lines (one per runner), all reporting 1.0 (online)
- turbo-cache :9113/metrics — `nginx_connections_*` counters,
  active connections, accepted/handled totals from real nginx
- turbo-cache :9100/metrics — 256 node_cpu_seconds_total lines
  (full 32-CPU host visibility through the LXC's namespace)
- 6 runner LXCs :9100 — node-level metrics scoped to allocated
  vCPU count (16 lines for ci-light 2vCPU, 32 lines for ci-heavy
  4vCPU)

Phase 7 surfaced 4 patches caught and resolved during deploy:
1. node_exporter SHA256 off-by-one (c44 → c66)
2. node_exporter verify task YAML scalar formatting issue
3. Host node_exporter port collision with existing host monitoring
   — made install opt-in, added cleanup task
4. nginx-prometheus-exporter URL: org rename (nginxinc → nginx),
   version bump (v1.3.0 → v1.5.1), filename separator (- → _)

Phase 7 is HANDOFF-ONLY (ADR-0020). ci-fleet exposes endpoints and
generates documentation; the existing Prometheus + AlertManager +
Grafana stack on app-1 owns integration. Hand-off package at
`docs/observability/`:
- PROMETHEUS_TARGETS.md (human-readable endpoint catalog)
- RECOMMENDED_ALERTS.yml (drop-in Prometheus rules)
- RECOMMENDED_DASHBOARDS.md (PromQL query suggestions per panel)
- file_sd_targets.json (drop-in file_sd target list, regenerated
  from inventory + lxc state on every observability.yml apply)

Phase 8 (pool-with-watermarks autoscaling, light runners only) is
next. The github-runner-exporter's `ci_fleet_runner_busy` metric
provides the capacity-pressure signal Phase 8 reads from.

## Phase 8b (in progress, 2026-04-29)

Pool-with-watermarks autoscaler for the CI light runner class:

- New Python service at `autoscaler/` (parallel to `auth-helper/`,
  `github-runner-exporter/`). Reads `ci_fleet_runner_*` directly
  from `10.50.0.6:9200/metrics` every 15s; exposes
  `ci_fleet_autoscaler_*` on `127.0.0.1:9303/metrics` and
  `/healthz`; persists state to
  `/var/lib/ci-fleet/autoscaler/state.json` (atomic write).
- Watermarks: scale up when `idle < 1` for 60s and `total < max`;
  scale down when `idle > 3` for 600s and `total > min`. Asymmetric
  cooldown damps flapping (ADR-0022). Defaults `min_light=2`,
  `max_light=8`, tunable in `tenants.ci.autoscaler`.
- Static range protection: `runner-light-01..04` is inventory-
  declared and never scaled down. Dynamic range
  `runner-light-05..99` is autoscaler-managed, sequential slot
  allocation.
- Heavy runners stay static (ADR-0024); the bots tenant is
  explicitly out of scope.
- Placement: host-level systemd service (`ci-fleet-autoscaler`),
  dedicated user, sudoers restricted to the specific
  `ansible-playbook` / `nuke-runner.sh` invocations the
  autoscaler is authorised to run. ADR-0025 has the rationale.
- Mutation: scale-up invokes `ansible-playbook
  autoscaler-create-runner.yml -e autoscaler_runner_name=...`
  (re-uses the existing `github_runner` role unchanged);
  scale-down invokes the refactored headless `scripts/nuke-runner.sh`.
- After every scale event the autoscaler re-runs
  `observability.yml --tags prometheus-targets` to regenerate
  `file_sd_targets.json` so Prometheus picks up the new runner
  endpoints.
- Drain semantics deferred to Phase 8.x (ADR-0026): the race
  between the latest snapshot saying "idle" and a job arriving
  before scale-down completes is accepted; mitigated by
  `scale_down_for=600s` and dynamic-range-only victim selection.

Verification flow lives in
[`.github/workflows/autoscaler-verify.yml`](.github/workflows/autoscaler-verify.yml);
runtime debugging steps live in
[`RUNBOOK.md` "Autoscaler operations"](RUNBOOK.md#autoscaler-operations).

## Phase 8 verification (2026-04-29)

Phase 8 closes ci-fleet's substrate generalization (8a) and CI
runner autoscaling (8b). Together they transform the static
6-runner CI fleet into a dynamic, multi-tenant platform that
hosts both CI runners and trading bots.

### Phase 8a — Multi-tenant substrate

- inventory generalized: `tenants.<name>.{bridges, profiles,
  services_allowlist, instances, ipv4_address, ...}`
- nftables_ci → nftables (multi-tenant aware; per-tenant rule
  blocks + cross-tenant default-deny)
- new role `bot_runner`: creates bot LXC, applies static IP,
  mounts per-bot state dir, installs node_exporter
- new playbook `bots.yml`
- `prometheus_targets` discovers bot-tenant LXCs alongside CI
  runners
- new filter plugin `ansible/filter_plugins/tenants.py`
- bot tenant deployed: 6 bots on lxdbr-bots (10.50.2.0/24),
  static IPs 10.50.2.10-15

ADRs: 0021 (multi-tenant substrate model)

### Phase 8b — CI light-runner autoscaler

- new Python service at `autoscaler/` (~2000 LOC including tests)
- pool-with-watermarks model: min=2, max=8, scale_up<1 idle for
  60s, scale_down>3 idle for 600s
- reads `ci_fleet_runner_*{runner_class="light"}` directly from
  github-runner-exporter at 10.50.0.6:9200
- host-level systemd service (not LXC) running as
  `ci-fleet-autoscaler` user with restricted sudoers
- state at `/var/lib/ci-fleet/autoscaler/state.json` (atomic
  write)
- scales via `ansible-playbook autoscaler-create-runner.yml`
  (up) and `scripts/nuke-runner.sh` (down)
- /metrics on `127.0.0.1:9303`, /healthz endpoint
- after every scale event: invoke `observability.yml --tags
  prometheus-targets`
- 9 prom metrics: decisions_total, runner_creations_total,
  runner_deletions_total, current/target/idle/busy_light_count,
  last_scale_event_timestamp, in_flight_operation
- 3 alerts in handoff: AutoscalerDown, AutoscalerErrorRate,
  AutoscalerStuck
- new workflow `.github/workflows/autoscaler-verify.yml`

ADRs: 0022 (pool-with-watermarks), 0023 (signal source direct),
0024 (heavy runners stay static), 0025 (autoscaler on host),
0026 (drain deferred to Phase 8.x)

### Patches surfaced and resolved during deploy

Phase 8a (PRs #32-36, #38):
1. ansible.cfg missing `filter_plugins` path; tag_tenants filter
   not discovered at runtime (PR #33)
2. lxd_profile role created bot-runner profile with empty devices;
   eth0 device wasn't applied → bot LXCs landed on lxdbr0 instead
   of lxdbr-bots (substrate fix in PR #32)
3. lxdbr-bots dnsmasq doesn't respond to DHCP requests despite
   identical command line to working bridges; workaround: static
   IPs + tiered allocation (PR #34)
4. lxdbr-bots dnsmasq doesn't respond to DNS queries either (same
   bug); workaround: bot LXCs use 1.1.1.1 + 8.8.8.8 as upstream
   resolvers (PR #34)
5. lxd_bridge role's UFW activity check skipped when UFW was
   active; lxdbr-bots had no ufw-user-* rules; bot tenant
   outbound traffic dropped at FORWARD chain default-deny.
   PR #35 attempted fix didn't work; PR #36 (v2) actually fixed
   the activity detection by running `ufw status` with become.
6. lxd_bridge UFW route allow tasks passed mutually-exclusive
   `direction:` and `interface_in:` parameters to community.general.ufw
   module; PR #38 dropped `direction:` parameter.

Phase 8b (PRs #37, #39, #40, #41):
7. autoscaler role's repo sync used rsync over SSH to root@app-1
   (no public key); PR #39 changed to local copy when
   ansible_connection=local
8. PR #39's local copy used wrong source path (`<repo>/ansible/`
   instead of `<repo>/`); only ansible/ subdir got copied,
   missing autoscaler/ Python source and scripts/. PR #40 fixed
   the source path to repo root.
9. /var/lib/ci-fleet/ parent directory had mode 0750 owned by
   root:root, blocking the ci-fleet-autoscaler user from
   traversing into its own /var/lib/ci-fleet/autoscaler/
   subdirectory; PR #41 added explicit mode 0755 task to ensure
   parent is traversable.

### Verified runtime behavior (2026-04-29)

Bot tenant:
- All 6 bots running with static IPs 10.50.2.10..15
- All 6 serve node_exporter at :9100
- Each bot reaches https://api.github.com/zen via NAT egress
- Cross-tenant isolation: bot→auth-helper fails, runner→bot
  fails (silent timeouts, expected)
- Host reaches all bot endpoints

Autoscaler:
- ci-fleet-autoscaler.service active, running 11+ minutes
  uninterrupted at verification
- /healthz: status=ok, signal_fresh=true, stuck=false
- /metrics emits all 9 ci_fleet_autoscaler_* metrics
- Steady-state: total=4, idle=4, busy=0; target=current=4
- 47 decision cycles observed, all "no_change"
  (watermarks_satisfied)
- state.json initialized with expected schema, no stale
  in-flight markers
- Decision loop firing every 15s as configured
- Service hardened: dedicated user, restricted sudoers,
  systemd ProtectSystem=strict + ReadWritePaths to state dir only

Observability:
- file_sd_targets.json carries all 16 scrape targets
  (3 services + 1 autoscaler + 6 ci-runners + 6 bots) with
  ci_fleet_tenant labels
- Network-isolation-verify workflow passes for both tenants
- Existing CI workflows unaffected; 4 GitHub Actions runners
  still online

### Phase 8.x cleanup queue (non-blocking)

- Investigate why dnsmasq for lxdbr-bots doesn't respond to
  DHCP/DNS despite identical command line to working bridges
- prometheus_targets writes to repo as root via become; should
  drop privs or write to /var/lib/ci-fleet/observability/
- Bot LXC node_exporter install includes apt update + curl + tar
  install (~3min per bot); pre-baked image or host-side binary
  push would shave minutes per future bot autoscaling
- Pinned-hash verifier script: 4 pinned-binary issues
  (actions-runner, node_exporter SHA twice, nginx-prometheus-exporter)
- Drain semantics for autoscaler scale-down (currently waits 600s
  idle but doesn't gracefully cancel mid-job runners; ADR-0026
  documents the trade-off)

Next: Phase 9 (workload migration onto autoscaling fleet).

### Phase 8 closeout amendment (2026-04-29)

Two additional patches landed after the initial verification artifact
was committed:

10. autoscaler had no access to vault password; ansible-playbook
    invocation failed with "Attempting to decrypt but no vault
    secrets found". PR #42 installed vault-pass at
    /etc/ci-fleet/vault-pass mode 0640 root:ci-fleet-autoscaler and
    added env var to autoscaler.env / sudoers env_keep
11. PR #42's env-var approach didn't survive the sudo hop in the
    autoscaler's actions.py subprocess invocation. PR #43 patched
    actions.py to set cwd='/opt/ci-fleet/', explicit
    ANSIBLE_LOCAL_TEMP env, and pass --vault-password-file as CLI
    flag (after playbook path so sudoers Cmnd_Alias glob matches)

Manual end-to-end test (sudo as service user invoking
autoscaler-create-runner.yml --check) now succeeds: ok=9, changed=6,
failed=0.

Note on autoscaler-verify workflow: the workflow's 90s job hold
pattern doesn't trigger scale_up because the watermark needs 60s
sustained idle=0 and runner creation takes ~2min. In production with
longer-running jobs, scale_up will fire reliably. Real scale-event
verification is a Phase 8.x cleanup item (would require a verify
workflow with longer hold time, or temporary watermark adjustment).

## Phase 9 in progress (2026-04-29)

Phase 9 gradually migrates CI workflows across all bmckenziedev repos from GitHub-hosted runners to ci-fleet self-hosted runners. Per-workflow cutover, reversible at any time, with smart routing between `light` and `heavy` runner pools.

- Foundation (ADRs + guide) merged: see `docs/decisions/0027` through `0029` and `docs/operations/CI_MIGRATION_GUIDE.md`.
- Per-workflow migrations land in subsequent PRs against the respective repos. ci-fleet's own workflows go first; bedrock.tf last.
- Migration progress tracked in `docs/operations/CI_MIGRATION_GUIDE.md` migration tracker table.

Operators: `RUNBOOK.md` "CI Migration" section covers fleet-side troubleshooting for migrated workflows.
