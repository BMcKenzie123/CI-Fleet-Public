# 0010 — Substrate vs. workload layering for `app-1`

- **Status:** accepted
- **Date:** 2026-04-27

## Context

ADR-0008 re-scopes `ci-fleet` as the infrastructure-as-code repo for
`app-1`. Within that scope, two kinds of Ansible roles now live in the
same repo:

- Roles that touch shared LXD-host state — bridges, profiles, the
  daemon itself, storage pools.
- Roles that deploy a specific service — auth-helper today, runners
  next, the bot fleet later.

These have different lifecycles. A bridge is created once and shared.
A runner LXC is recreated on every job. A profile is shared by the
runner fleet *and* future tenants. Mixing concerns ("the runner role
also creates the bridge it sits on") was the Phase 1 mistake we are
correcting.

The question this ADR settles: *how* we keep them separate, and what
the contract between them looks like.

## Decision

Adopt a strict two-tier model:

1. **Substrate roles** (`lxd_host`, `lxd_storage`, `lxd_bridge`,
   `lxd_profile`) own LXD-host state. They are driven by a single
   inventory file —
   `ansible/inventory/production/group_vars/lxd_hosts/lxd_state.yml`
   — and orchestrated by `ansible/playbooks/lxd-substrate.yml`.
   Substrate roles are workload-agnostic: they declare *what
   primitives exist*, not *which workloads use them*.

2. **Workload roles** (`github_app_auth`, future
   `github_runner`, future `bot_fleet_*`) deploy services that
   **consume substrate primitives by name**. They list profiles
   (`profiles: [default, auth-helper]`), reference bridge names
   (`parent: lxdbr-ci`), and never re-declare those primitives
   inline.

3. **Order matters.** Substrate is applied first, then workloads.
   `site.yml` enforces this; `lxd-substrate.yml` is the standalone
   substrate apply for day-2 changes.

Concrete consequence: the auth-helper LXC's bridge attachment,
`raw.idmap`, `security.nesting`, and host App key bind-mount move
from `github_app_auth/tasks/main.yml` (where Phase 1 had them inline)
into a substrate-declared `auth-helper` profile. The workload role
declares only the operator-checkout source bind-mount (which is not
shared substrate state).

## Consequences

### Positive

- **One source of truth per primitive.** A bridge is declared in
  `lxd_state.yml`. Full stop. No second copy in a runner role's
  `community.general.lxd_container` call drifts from the first.
- **Re-runs are cheap.** Substrate apply against a stable host
  reports `0 changed`. Workload apply against a stable workload
  reports `0 changed`. Either layer can be re-run independently.
- **Mental model for triage is sharp.** When a runner LXC fails to
  attach to its bridge, the operator asks: is the bridge in
  `lxd_state.yml`? Did substrate apply succeed? If yes-and-yes,
  the problem is in the workload. If no, it's substrate.
- **New tenants are cheap.** Adding the bot fleet means: declare a
  `bot-base` profile in `lxd_state.yml`, write a workload role that
  references it, deploy. No new bridge, no new firewall logic.

### Negative

- **Two playbooks instead of one.** `site.yml` chains them, but
  operators have to remember substrate goes first when running
  ad-hoc. Mitigation: `site.yml` is the canonical entry point; the
  standalone `lxd-substrate.yml` is for substrate-only days.
- **Workload roles are slightly less self-contained.** A reader of
  `github_app_auth` no longer sees the full LXC config in one file.
  Mitigation: the role's README points at the `auth-helper` profile
  in `lxd_state.yml`, and the profile name is the same as the
  workload, so the trail is short.
- **A misdeclared profile breaks every workload that uses it.**
  This is true of any shared resource. Mitigation: substrate
  Molecule scenarios for `lxd_bridge` and `lxd_profile`, plus the
  `--check --diff` discipline before apply.

### Neutral

- Some primitives are arguably "neither" — e.g. the host's
  Prometheus scrape config knows about bridge IPs. We classify those
  as workload state (specifically, observability workload state)
  because they *consume* the bridge address rather than declare it.
  Reasonable people could disagree; this ADR fixes the rule so we
  stop debating it case-by-case.

## Alternatives considered

### Option A — One mega-role per tenant (substrate inlined)

Each workload role manages its own bridge, profile, container, and
service. Phase 1's structure. Rejected — the walled-garden + ci-fleet
collision is exactly this failure mode, and it gets worse with each
tenant.

### Option B — Substrate as a separate Galaxy collection

Pull `lxd_host`, `lxd_bridge`, `lxd_profile`, `lxd_storage` out into
their own ansible-galaxy collection consumed by both this repo and
future tenant repos. Tempting at scale; rejected today because:

- We have one host and one operator. The packaging overhead (separate
  CI, semver releases, Galaxy publishing) is real and the benefit
  (cross-repo reuse) is hypothetical until the bot fleet actually
  lands.
- Once two real tenants share substrate, revisit this. Promoting an
  in-repo role to a Galaxy collection is a mechanical refactor; we
  defer until the win is concrete.

### Option C — Tenant-namespaced profiles only (no shared `ci-base`)

Every workload has its own dedicated profile, no sharing. Avoids the
shared-resource failure mode of "one profile, many breakers", but
loses the actual benefit of substrate (declare common config once).
Rejected: we can mitigate the failure mode with Molecule and review;
we can't get back the de-duplication.

## References

- ADR-0008 — repo scope (why substrate exists in this repo).
- ADR-0011 — substrate firewall integration (a specific case of
  this layering — UFW lives in `lxd_bridge`, not a sibling firewall
  role).
- `ansible/playbooks/lxd-substrate.yml` — orchestration order.
- `ansible/inventory/production/group_vars/lxd_hosts/lxd_state.yml`
  — single source of truth.
- `docs/diagrams/substrate-layering.mermaid` — visual.
