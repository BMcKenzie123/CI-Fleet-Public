# ADR-0030: Deploy tenant for bot-deploy runner

## Status
Accepted (Phase 8x).

## Context
Milestone 1 of the autobot-fork-of-fork repo deploys TF2 trading bot
software into the substrate's bot-XX LXCs. The deploy needs a GitHub
Actions self-hosted runner registered against the autobot-fork-of-fork
repo (org-wide registration, label `bot-deploy`).

The runner has to live somewhere on the LXD substrate, reach bot LXCs
to apply Ansible against them, and reach auth-helper for runner
registration tokens. Three placement options were considered:

1. ci tenant (extends ci's services bridge). Cheapest in
   substrate work; mixes "deploys autobot software" with "runs CI
   for ci-fleet repo." Compromised runner reaches the entire ci
   tenant including auth-helper.
2. bots tenant (lives on lxdbr-bots). ADR-0021 explicitly says
   bots have no GitHub identity; placing a GitHub-registered runner
   here would violate that boundary.
3. New deploy tenant (own bridge, own profile, own policy).
   Most substrate work; cleanest blast-radius separation; matches
   the substrate's tenant-of-record model.

The reach mechanism between bot-deploy runner and bot LXCs has the
same three options the autobot-fork-of-fork milestone 1 doc named:
LXD socket exposed into the runner LXC, runner-on-host, or SSH from
runner LXC to bot LXC. SSH is the conservative industry-standard
choice and limits worst-case compromise to the bot fleet (vs.
substrate-wide for the LXD socket option).

## Decision
- New `deploy` tenant on bridge lxdbr-deploy (10.50.3.0/24), one
  workload profile `bot-deploy`.
- bot-deploy runner registered ORG-WIDE with label `bot-deploy`;
  GitHub workflow's `runs-on:` matches against the label.
  Repo-scoping deferred — auth-helper code change to issue
  repo-scoped tokens is non-trivial; revisit if non-vetted external
  PRs ever target this runner.
- Reach mechanism: SSH from bot-deploy runner LXC to bot LXCs.
  bot_runner role gains an sshd install + a `deploy` system user
  with sudoers to `become_user: tf2bot`. SSH key managed via vault.
- Cross-tenant traffic is NOT permitted by default (the substrate's
  inherited model). The deploy tenant declares two explicit
  exceptions in its `cross_tenant_allowlist`:
    - deploy → bots:22 (SSH for Ansible)
    - deploy → ci:auth-helper:8080 (runner registration tokens)
  These render as nftables accept rules ordered BEFORE the
  cross-tenant default-deny matrix.

## Consequences
- The substrate's tenant model now sanctions cross-tenant traffic
  via the new `cross_tenant_allowlist` schema. This is a strict
  superset of the previous "in-tenant only" model: tenants without
  cross-tenant exceptions are unaffected.
- ADR-0021 amended: "bots tenant has no GitHub identity" remains
  true; "bots receive deploys via SSH from the deploy tenant" is
  the new sanctioned path.
- Adding a runner-fleet for a different repo (e.g. checkpaint.tf,
  bedrock.tf) is now: declare a new entry in the deploy tenant's
  runners list (or extend the deploy tenant with a new
  cross_tenant_allowlist entry pointing at a new target tenant).
- A future migration to repo-scoped tokens is a localized change
  to auth-helper + the github_runner role; this ADR does not
  block it.

## Alternatives considered
- Option 1 (ci tenant): mixes blast radius. Rejected on
  separation-of-concerns grounds.
- Option 2 (bots tenant): violates ADR-0021. Rejected.
- LXD socket exposure: works for solo-operator substrates but is a
  known anti-pattern in multi-tenant setups, and the substrate is
  multi-tenant by design. SSH is the conservative answer that
  matches the model.
- Runner-on-host: dismissed earlier in the architecture
  conversation; substrate's "runners are LXCs" pattern is binding.

## Follow-ups
- PR-A initially shipped without the `ct state established,related
  accept` rule in the forward chain. PR-C-fix added it after symptoms
  surfaced when the bot-deploy runner could not reach auth-helper.
  The rule is the standard nftables forward-chain idiom; we should
  not have skipped it.

## Follow-up: deploy sudoers expanded to (ALL)

The original PR-B sudoers rule limited deploy to becoming tf2bot
only. PR-D-prep expanded this to (ALL) because autobot-fork-of-
fork's tf2bot role does most work as root (apt, useradd,
systemd) with selective drops to tf2bot for git/npm. The
container is the security boundary; restricting sudo within a
single-purpose bot LXC did not provide meaningful isolation.
