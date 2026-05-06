# `bot_runner`

Provisions a single bot LXC slot on the bots tenant. Phase 8a,
substrate-only — the role hands off at the LXC + state-mount +
node_exporter boundary. Bot software (the actual TF2 trading agent)
is deployed by the
[autobot-fork-of-fork](https://github.com/bmckenziedev/autobot-fork-of-fork)
repo against the slots this role creates; substrate has no
opinions about it.

See [ADR-0021](../../../docs/decisions/0021-multi-tenant-substrate.md)
for the multi-tenant substrate model and why bot software install
lives outside this repo.

## What it does

1. Validates the substrate-declared `bot-runner` profile exists
   (i.e. `lxd-substrate.yml` has applied at least once).
2. Creates `/var/lib/ci-fleet/bots/<name>/` on the host (per-bot
   state directory; root:root 0755).
3. Creates the LXC with `default + bot-runner` profiles, attached
   to `lxdbr-bots` via the substrate profile. The per-bot host
   state directory is bind-mounted as `/var/lib/bot` inside the
   container.
4. Installs `node_exporter` inside the LXC (pinned binary, 0.0.0.0:9100).
5. Installs `openssh-server` inside the LXC and enables the `ssh`
   service so the bot-deploy runner LXC can reach it on TCP/22.
6. Creates a `deploy` system user inside the LXC (home at
   `/home/deploy`, shell `/bin/bash`).
7. Writes `/home/deploy/.ssh/authorized_keys` with the bot-deploy
   runner's SSH public key (from vault), 0600, owned by `deploy`.
8. Drops a `/etc/sudoers.d/deploy` rule allowing `deploy` to run
   any command as any user (including root) without a password
   (validated with `visudo -cf` before install).

## What it does NOT do

- **Bot software install.** That's the autobot repo's job.
- **Steam credentials / bot config / cookies.** Those land on the
  host state directory through the autobot deployment.
- **systemd units for the bot agent.** Autobot owns those.
- **Cross-bot isolation.** Bots on the same `lxdbr-bots` bridge can
  reach each other (peer traffic is bridged at L2 and never enters
  the inet forward hook — same limitation as CI peer-runner
  isolation, ADR-0014).

## Variables

| Variable                   | Default                                          | Description                                         |
|----------------------------|--------------------------------------------------|-----------------------------------------------------|
| `bot_name`                 | `""` (required)                                  | LXC name + state directory component.               |
| `bot_profile`              | `bot-runner`                                     | Substrate-declared profile to apply.                |
| `bot_profiles`             | `[default, {{ bot_profile }}]`                   | Full LXD profile list applied to the container.     |
| `bot_host_state_root`      | `/var/lib/ci-fleet/bots`                         | Tenant-wide host state root.                        |
| `bot_host_state_dir`       | `{{ bot_host_state_root }}/{{ bot_name }}`       | Per-bot host state directory.                       |
| `bot_container_state_path` | `/var/lib/bot`                                   | Where the host state is bind-mounted in the LXC.    |
| `bot_host_staging_root`    | `/var/lib/ci-fleet/bot-runner-staging`           | Host root for staged provisioning files.            |
| `bot_host_staging_dir`     | `{{ bot_host_staging_root }}/{{ bot_name }}`     | Per-bot host staging directory (off the bind-mount).|
| `lxd_image_server`         | `https://cloud-images.ubuntu.com/releases`       | LXD image source (matches runner LXCs).             |
| `lxd_image_protocol`       | `simplestreams`                                  | LXD image protocol.                                 |
| `lxd_image_alias`          | `noble`                                          | Image alias.                                        |
| `bot_deploy_user`          | `deploy`                                         | Username of the SSH-reachable deploy account.       |
| `bot_deploy_ssh_pubkey`    | `{{ vault_bot_deploy_ssh_pubkey }}`              | Deploy runner's SSH pubkey (sourced from vault).    |

## The `deploy` user's sudoers scope

The sudoers entry grants the deploy user passwordless sudo to any
user (`ALL=(ALL) NOPASSWD: ALL`). This intentionally includes root,
because autobot-fork-of-fork's deploy needs root for apt install,
useradd, systemd unit creation, and service start. The container is
the security boundary
([ADR-0021](../../../docs/decisions/0021-multi-tenant-substrate.md),
[ADR-0030](../../../docs/decisions/0030-deploy-tenant-and-bot-deploy-runner.md));
the deploy/tf2bot user split inside one bot LXC is hygiene, not
isolation.

## Usage

```yaml
# Typical: from bots.yml playbook, looped per slot.
- name: Provision bot tenant slots
  hosts: app1
  become: true
  tasks:
    - name: Apply bot_runner role per declared bot
      ansible.builtin.include_role:
        name: bot_runner
      vars:
        bot_name: "{{ item.name }}"
      loop: "{{ bots }}"
      loop_control:
        label: "{{ item.name }}"
```

## Idempotency

- Host state directory: `file: state=directory` no-ops when present.
- LXC creation: `community.general.lxd_container` short-circuits on
  existing containers with matching state.
- node_exporter: pinned-version gate (the role re-skips on existing
  install with the same SHA256).

A clean re-run reports `0 changed`.

## Dependencies

- LXD substrate must have applied (`lxdbr-bots` bridge + `bot-runner`
  profile present).
- `node_exporter` role (invoked inline via `include_role`).

## Where it fits

`bots.yml` is the per-tenant playbook entry point. It iterates the
`bots` inventory list (sourced from `tenants.bots.bots`) and applies
this role once per slot. The bots tenant playbook is independent of
`runners.yml`; both consume the same substrate.
