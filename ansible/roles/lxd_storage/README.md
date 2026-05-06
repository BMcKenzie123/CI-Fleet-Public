# `lxd_storage`

Validates that LXD storage pools listed in `lxd_storage_pools_required`
exist on the target host. **Read-only by design**: this role never
creates, modifies, or deletes a pool.

## Why is pool creation out of scope?

Pool creation is dangerous in ways bridge or profile creation isn't:

- A `dir` pool aimed at the wrong path silently fills the root filesystem.
- A `zfs`/`btrfs` pool consumes a whole block device or zvol — a typo
  in the device path can destroy data on the host.
- Pool driver decisions (zfs vs. btrfs vs. dir) are operator/host-level
  decisions, not workload-level ones; encoding them in substrate runs
  the risk of one playbook re-flow rebuilding storage.

The substrate playbook runs every apply. Storage creation should run
once per host, deliberately, with the operator watching. A future
Phase 2.x will introduce `lxd_storage_create` as an explicitly opt-in
task (gated by `--tags storage_init`) for fresh-host setup. Until
then, pool creation is documented in `RUNBOOK.md` as a one-time manual
step.

See ADR-0010 (substrate vs. workload layering) for the layering
rationale.

## What it does

For each pool in `lxd_storage_pools_required`:

1. Confirms the pool exists. Fails clearly with a `lxc storage create`
   hint if not.
2. Captures the pool's `lxc storage show` output into `ansible_facts`
   (key: `lxd_storage_pool_facts[<name>]`) for downstream consumers
   that want to assert on driver/size.

## Variables

| Variable                       | Default | Description                                       |
|--------------------------------|---------|---------------------------------------------------|
| `lxd_storage_pools_required`   | `[]`    | List of `{name: <pool>}` dicts that must exist.   |

## Dependencies

- `lxd_host` (for daemon validation) — but the substrate playbook
  orchestrates ordering rather than this role declaring it as a hard
  meta dependency, so the role can be invoked standalone in tests.

## Usage

```yaml
lxd_storage_pools_required:
  - name: default
```

Run via `ansible/playbooks/lxd-substrate.yml` (between `lxd_host` and
`lxd_bridge`).

## Status

Phase 2 — implemented (read-only).
