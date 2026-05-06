# 0004 — No Proxmox, no Terraform

- **Status:** accepted
- **Date:** 2026-04-27

## Context

We have one bare-metal host (`app-1`, i9-9900K, 128 GB), a small
number of long-lived components (auth-helper, turbo-cache, runners),
and a single operator. The operator already runs Ansible playbooks
against `app-1` from a separate dev repo with established conventions
for inventory, vaulting, and module choice.

Two tools come up often in self-hosted infrastructure conversations:

1. **Proxmox** as a hypervisor / VM manager.
2. **Terraform** as the IaC layer for provisioning.

Both are credible. Both add operational surface. The question is
whether they earn it given the actual shape of this deployment.

## Decision

Use neither.

- The host runs LXD directly on Ubuntu. No Proxmox.
- Provisioning is done with Ansible playbooks. No Terraform.

## Consequences

### Positive

- One layer of abstraction over the host instead of two. Debugging stays
  local: `lxc list`, `journalctl`, `nft list ruleset`.
- One IaC tool to learn and lint. Roles and playbooks are the source of
  truth, end to end.
- No state file to manage, lose, lock, or share. Ansible is converging
  against the live host on every run.
- Smaller attack surface — Proxmox web UI, Terraform Cloud, etc., are not
  in the picture.

### Negative

- No web UI for the hypervisor. Operators use `lxc` and `ssh`. Acceptable
  given the operator profile.
- Re-provisioning a fresh host requires the bootstrap playbook + an
  initial install. There's no Terraform module that conjures a new VM
  from a cloud provider — but this is a single-host on-prem deployment;
  there's nothing to conjure.
- If the org grows to multiple hosts later, this decision should be
  revisited. Multi-host orchestration is exactly where Terraform earns
  its keep.

### Neutral

- Ansible's idempotency is weaker than Terraform's plan/apply guarantees,
  in the sense that it doesn't refuse to run when state has drifted. We
  partially compensate with `--check --diff` in the runbook, and with
  molecule's idempotence step in role tests.

## Alternatives considered

### Option A — Proxmox + LXD inside

Adds a hypervisor we don't need. Containers are not VMs; running them
inside a Proxmox VM stacks two virtualization layers for no benefit.

### Option B — Terraform + Ansible

Standard "Terraform provisions, Ansible configures" split. No
provisioning to do here — the host is already a host. Terraform would
exist only to call out to the LXD provider, which Ansible already does
natively via `community.general.lxd_*`.

## References

- ADR-0001 (LXD over Docker).
- `community.general.lxd_container` module:
  <https://docs.ansible.com/ansible/latest/collections/community/general/lxd_container_module.html>
