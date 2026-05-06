# `lxd_host`

Validates that the LXD daemon on the target host is installed,
initialised, reachable, and at a version substrate roles support.
**Does not install LXD, run `lxd init`, or create storage pools.**
Substrate adopts a host that has already been prepared by the operator.
A future `lxd_storage_create` phase (gated behind explicit opt-in) will
own pool creation; see ADR-0010.

This role is the first thing the substrate playbook runs. If something
here fails, every downstream substrate role would also have failed — so
failing fast with a clear message is the point.

## What it checks

| Check                                | Behaviour on failure                |
|--------------------------------------|-------------------------------------|
| `lxc` client on PATH                 | Fail with install hint              |
| Daemon reachable (`lxc info`)        | Fail (real LXD error surfaced)      |
| Server version ≥ `lxd_required_version_min` | Warn (does not fail)         |
| `lxd init` has been run (default profile exists) | Fail with init hint     |
| Operator user is in the `lxd` group  | Warn (does not fail)                |
| Declared default storage pool exists | Fail with pool-create hint          |

## Variables

| Variable                       | Default                  | Description                                          |
|--------------------------------|--------------------------|------------------------------------------------------|
| `lxd_required`                 | `true`                   | Set false to make every check a warn instead of fail.|
| `lxd_required_version_min`     | `"5.21"`                 | Minimum LXD server version (warn-only).              |
| `lxd_operator_user`            | `{{ ansible_user_id }}`  | User expected to be in the `lxd` group.              |
| `lxd_default_storage_pool`     | `"default"`              | Pool name that must exist.                           |

## Dependencies

None. This is the substrate's entry point.

## Usage

```yaml
- hosts: app1
  connection: local
  roles:
    - role: lxd_host
```

Typically run via `ansible/playbooks/lxd-substrate.yml`.

## Status

Phase 2 — implemented.
