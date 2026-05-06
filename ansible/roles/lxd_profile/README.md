# `lxd_profile`

Declarative LXD profiles. Drives profile state from the `lxd_profiles`
inventory variable; creates missing profiles and updates ones that
have drifted from declared state. Workloads consume substrate profiles
by referencing them in their own `community.general.lxd_container`
calls (`profiles: [default, ci-light]`), keeping workload roles small.

## Profile spec

Each entry in `lxd_profiles` is a dict:

| Field         | Required | Description                                            |
|---------------|----------|--------------------------------------------------------|
| `name`        | yes      | Profile name.                                          |
| `description` | no       | Free-form description; stored as `user.description`.   |
| `config`      | no       | LXD config keys (e.g. `limits.cpu`, `security.nesting`,|
|               |          | `raw.idmap`).                                          |
| `devices`     | no       | Named-device dict; values follow LXD's device spec.    |

## Merge vs. replace

`lxd_profile_strategy` controls how the role handles existing keys/
devices that the inventory does **not** mention:

- **`merge` (default)** — substrate-declared keys/devices win on
  conflict; existing keys/devices we don't declare are preserved.
  This protects ad-hoc operator additions (a debug device added by
  hand via `lxc profile device add` for triage stays put).
- **`replace`** — substrate fully replaces the profile. Operator
  additions are wiped on every apply. Use this if the host is
  expected to be 100 % declarative and any drift is a bug.

The trade-off: `merge` is forgiving but means `lxc profile show` may
show fields that `tenants.yml` does not. `replace` is the
"infrastructure as the only source of truth" stance.

For ci-fleet's setup we run with `merge`; the substrate is shared with
operator-driven debugging on `app-1`.

## Profile-in-use behaviour

Most LXD config keys can be modified while a container is running.
A few cannot — most commonly, reducing `limits.memory` below current
usage. When that happens, LXD returns an error referencing "in use";
the role surfaces that error verbatim rather than masking it. Operator
must stop the affected container, retry, and start it again.

## Variables

| Variable                | Default  | Description                                  |
|-------------------------|----------|----------------------------------------------|
| `lxd_profiles`          | `[]`     | List of profile specs (see above).           |
| `lxd_profile_strategy`  | `merge`  | `merge` or `replace`. See above.             |

## Example inventory

```yaml
lxd_profiles:
  - name: ci-base
    description: "Base profile for all ci-fleet LXC workloads"
    config:
      security.nesting: "true"
    devices:
      eth0:
        type: nic
        nictype: bridged
        parent: lxdbr-ci

  - name: ci-light
    description: "Lightweight CI runner: 2 vCPU / 4GB RAM"
    config:
      limits.cpu: "2"
      limits.memory: "4GB"
    devices:
      eth0:
        type: nic
        nictype: bridged
        parent: lxdbr-ci
```

## Dependencies

None. Substrate playbook orchestrates ordering — bridges must exist
before profiles that reference them.

## Status

Phase 2 — implemented.
