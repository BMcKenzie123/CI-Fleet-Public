# 0025 — Autoscaler runs on the host (not in an LXC)

- **Status:** accepted
- **Date:** 2026-04-29

## Context

Every other ci-fleet workload (auth-helper, github-runner-exporter,
turbo-cache, the runners themselves) runs inside an LXC on a
dedicated bridge. The pattern came out of ADR-0001 (LXD over
Docker) and ADR-0009 (auth-helper source permissions): if the
substrate gives us cheap, fast LXC slices, the default placement
for new workloads is "in an LXC".

Phase 8b's autoscaler breaks the pattern. It needs to:

- Run `lxc launch` / `lxc delete` against the host's LXD daemon to
  create / destroy runner LXCs.
- Run `ansible-playbook` against the host's Ansible install with
  the production inventory.
- Run `scripts/nuke-runner.sh` (which calls `gh api` and `lxc
  delete`).

Running these from inside an LXC is technically possible — bind-
mount the LXD socket, install Ansible, etc. — but the threat model
flips: an LXC that can drive `lxc delete` is not meaningfully more
isolated than the host. The "LXC isolates the workload" property
that justifies all the other LXC placements (each runner is
hostile-by-default code; auth-helper holds the App key) does not
apply: the autoscaler's job *is* to mutate substrate.

We considered three placements:

1. **In an LXC with the LXD socket bind-mounted in.** Symbolic
   isolation that the threat model says is hollow.
2. **As a privileged Docker container on the host.** Same threat-
   model issue plus a new runtime (Docker) on the host that
   nothing else uses.
3. **As a host systemd service running as a dedicated unprivileged
   user with sudoers restricted to the specific binaries it
   needs.** Privilege scoped to the exact mutation surface the
   autoscaler is authorised to use.

Option 3 makes the threat model legible: "the autoscaler IS the
substrate-mutation account". A compromise of the autoscaler is a
compromise of the runner fleet, and only of the runner fleet (the
sudoers entries can't reach auth-helper, the bridge, the host
firewall, prod, etc.).

## Decision

Deploy the autoscaler as a host-level systemd service running as
a dedicated `ci-fleet-autoscaler` user. The user is system-account-
shaped (no login shell, system-uid range, no home-dir). A
sudoers drop-in (`/etc/sudoers.d/ci-fleet-autoscaler`) grants
NOPASSWD on exactly three command shapes:

- `ansible-playbook -i <production-inventory>
  ansible/playbooks/autoscaler-create-runner.yml *`
- `ansible-playbook -i <production-inventory>
  ansible/playbooks/observability.yml --tags prometheus-targets`
- `scripts/nuke-runner.sh runner-light-*`

The systemd unit applies the standard hardening surface
(`ProtectSystem=strict`, `ProtectKernelTunables`, `RestrictNamespaces`,
etc.). `NoNewPrivileges` is left `false` because the service
escalates via `sudo`; this is documented in-line in the unit.

## Consequences

### Positive

- Privilege scope is the smallest set of mutations the autoscaler
  needs — and they're whitelisted by exact path + argument
  pattern, not just "ansible-playbook *".
- The threat model is legible: autoscaler compromise === runner
  fleet compromise. No accidental power over auth-helper, host
  firewall, prod, or the bots tenant.
- Operational visibility is good: `journalctl -u
  ci-fleet-autoscaler` is a single source for the loop's structured
  logs. No nested LXC log forwarding.

### Negative

- The autoscaler is a host-level surface, where the rest of
  ci-fleet's services live in LXCs. The README and ARCHITECTURE
  doc need to call this out explicitly so readers don't assume
  the LXC placement on next read.
- Sudoers drop-ins drift over time if not maintained; we mitigate
  by templating it from inventory and validating with `visudo -cf`
  before install.

### Neutral

- The autoscaler's `/metrics` endpoint binds `127.0.0.1:9303` on
  the host (originally `:9300`; moved in PR #57 to clear a collision
  with bedrock.tf's proxy_broker, which holds 9300-9302). Off-host
  Prometheus scraping uses the same ssh-tunnel / agent pattern
  documented for host metrics in PROMETHEUS_TARGETS.md.

## Alternatives considered

### LXC with LXD socket bind-mount

Keeps the placement pattern uniform. Threat-model improvement is
illusory: an LXC with `lxc delete` rights is the host. Adds an
extra hop (LXC → LXD socket → host) for no security benefit.

### Privileged Docker container

Same threat-model issue plus a new runtime on the host. Docker is
not used anywhere else in ci-fleet's host scope.

### Run as root with no sudoers

Cheapest. Loses the "what is the autoscaler authorised to do?"
audit surface — every host operation is in scope. Rejected.

## References

- ADR-0001 — LXD over Docker.
- ADR-0009 — Auth-helper source permissions.
- ADR-0014 — Bridge split for runner isolation.
- `ansible/roles/autoscaler/templates/sudoers.j2`,
  `ansible/roles/autoscaler/templates/ci-fleet-autoscaler.service.j2`.
