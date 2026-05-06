# 0008 — ci-fleet is the infrastructure-as-code repo for app-1

- **Status:** accepted
- **Date:** 2026-04-27

## Context

`ci-fleet` was scoped at Phase 0 as "the self-hosted CI runner platform
for `app-1`." Phase 1 implemented exactly that scope: a GitHub App,
the `auth-helper` service, an `lxdbr-ci` bridge, and Ansible roles to
deploy them.

Phase 1 verification on `app-1` exposed a layering problem the
original scope missed:

- The `lxd_bridge` role was a Phase 0 stub. Bringing the auth-helper
  online required *manually* running `lxc network create lxdbr-ci …`,
  setting bridge DHCP/DNS by hand, applying UFW allow rules from the
  shell, and pinning `raw.idmap` via inline `community.general.lxd_container`
  config in the workload role.
- That manual surface was documented as a "Bootstrap" section in
  RUNBOOK.md (commit `fda9f65`) — explicitly flagged as obsolete once
  Phase 2 landed. It accumulated about a dozen `sudo` lines that
  nothing else in the repo verified.
- The walled-garden container (running on `app-1` for a different
  project) had also been hand-attached to the host's existing
  `lxdbr0`. Two manual users of LXD on the same host, both maintained
  on the side, was already a drift risk. The bot fleet and a
  `forecast.tf` deploy are scheduled for the same host. Three or four
  hand-managed tenants is not a layer; it's a near-term outage.

The trigger for revisiting scope: every "thing on `app-1` that is not
just CI" *also* wants the same primitives — a bridge, profiles, host
firewall integration, storage. The CI runner role is one tenant of
that layer, not the layer itself.

## Decision

Re-scope `ci-fleet` as the **infrastructure-as-code repo for `app-1`**.

Concretely:

- The repo owns the **substrate** (LXD daemon expectations, bridges,
  profiles, storage validation, host firewall integration).
- The repo continues to own its **CI workload** (auth-helper, runners,
  turbo-cache, observability).
- Future tenants of `app-1` (the bot fleet, `forecast.tf`, anything
  else) own their *own* application code and CI configs in their own
  repos, but **consume substrate primitives by reference** — same
  `lxdbr-ci`, same `ci-light` profile shape, same UFW conventions.
  They don't fork their own bridges or per-tenant LXD daemons.
- The substrate's source of truth is
  `ansible/inventory/production/group_vars/lxd_hosts/lxd_state.yml`,
  applied by `ansible/playbooks/lxd-substrate.yml`.

Naming and repo identity stay `ci-fleet` rather than e.g. `app-1-infra`:
the CI fleet is still the largest tenant and the original framing
(cost-driven self-hosted runners) drives the host's whole reason for
existing. Renaming would churn URLs and Vault paths for marginal
clarity.

## Consequences

### Positive

- One repo, one PR template, one CI pipeline gates substrate changes.
  No "but who owns the bridge?" Slack threads.
- Drift is detectable: `ansible-playbook lxd-substrate.yml --check` is
  the answer to "what differs from declared?" Today there is no such
  question to ask.
- Adding a new tenant on `app-1` is a doc + ADR exercise plus a
  declared profile in `lxd_state.yml`. The tenant's repo never has to
  know how `lxdbr-ci` was made, only that it exists and what name to
  reference.
- Phase 1's manual bootstrap section is replaced with three short
  prerequisites (LXD installed, `lxd init` run, operator in `lxd`
  group). Substrate validates and orchestrates everything past that.

### Negative

- The repo's scope is now bigger than its name suggests. Onboarding
  costs an extra paragraph: "ci-fleet is the infra repo, of which CI
  is the largest workload."
- A bug in substrate now affects every tenant on the host, not just
  the runner fleet. We accept this as the price of having a substrate
  in the first place; the alternative (per-tenant ad-hoc LXD touch)
  has the same blast radius without the change-management.

### Neutral

- The same rule of thumb that already governs the runner fleet —
  idempotent roles, ADR per architectural decision, Molecule for
  state-managing roles — extends naturally to substrate roles.
  No new policy.

## Alternatives considered

### Option A — Spin up a separate `app-1-substrate` repo

Cleanest naming, separate concerns. Rejected:

- Two repos to keep in lockstep (the auth-helper deploy depends on
  the bridge; the bridge depends on substrate's UFW rules; CI changes
  to one need to know about the other).
- Vault duplication: today `ci-fleet`'s `vault.yml` already holds
  GitHub App secrets for `app-1`; splitting substrate into a second
  repo means a second vault setup or a shared vault with cross-repo
  symlinks, both worse than the status quo.
- Two PR review surfaces, two CI pipelines, two ADR streams. The
  benefits of separation don't outweigh the coupling overhead at our
  scale (one operator, one host).

### Option B — Continue treating substrate as out-of-band manual work

Keep the Phase 1 "Bootstrap" section in RUNBOOK.md, document each new
tenant's bridge/profile additions as additional manual steps. Rejected
for the obvious reasons: drift is silent, manual steps rot, the
walled-garden vs. ci-fleet layering already proved this doesn't
scale to two tenants, let alone four.

### Option C — Per-tenant LXD daemons (one per project)

Operationally absurd on a single host with one operator. The whole
point of LXD on `app-1` is shared kernel + per-tenant isolation; we'd
be paying the kernel cost without the shared substrate's benefits.
Mentioned only to explicitly rule it out before someone proposes it.

## References

- ADR-0001 — LXD over Docker (the original substrate choice).
- ADR-0010 — substrate vs. workload layering (the structural
  consequence of this scope expansion).
- ADR-0011 — substrate firewall integration (the bridge ↔ UFW
  coupling decision that fell out of this).
- Phase 1 verification commit `fda9f65` (introduced the bootstrap
  section that this Phase supersedes).
- `ansible/playbooks/lxd-substrate.yml` and
  `ansible/inventory/production/group_vars/lxd_hosts/lxd_state.yml`.
