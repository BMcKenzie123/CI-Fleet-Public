# `github_app_auth`

Deploys the `auth-helper` service into its own LXD container. The
service signs JWTs with the GitHub App private key, exchanges them for
installation tokens, and exposes a `POST /registration-token` endpoint
that runners call on startup.

The App private key is bind-mounted from the host
(`/etc/ci-fleet/gh-app.pem`) into the container read-only. It never
lives on a runner container and is not copied — only the LXC mount
path references the file.

## What it does

1. Validates the App private key is present on the host and the
   GitHub App config (id, installation id, org) is supplied.
2. Creates an LXD container `auth-helper` attached to `lxdbr-ci` at a
   static IP (`10.50.0.5` by default).
3. Bind-mounts the App private key (read-only) and the local
   `auth-helper/` source tree into the container.
4. Installs Docker inside the container.
5. Builds the auth-helper image from the bind-mounted source.
6. Runs the container with `APP_ID`, `INSTALLATION_ID`, `ORG_NAME` env
   vars from the vault.
7. Installs a host-level systemd unit
   (`ci-fleet-auth-helper.service`) that brings the LXC up on boot
   and restarts it on failure.
8. Polls `http://10.50.0.5:8080/healthz` until 200; fails the play if
   the helper does not come up within
   `auth_helper_health_retries * auth_helper_health_delay` seconds
   (~60s by default).

## Variables

| Variable                          | Default                                       | Description                                          |
|-----------------------------------|-----------------------------------------------|------------------------------------------------------|
| `auth_helper_container`           | `auth-helper`                                 | LXC name.                                            |
| `lxd_image_server`                | `https://cloud-images.ubuntu.com/releases`    | LXD image remote (Canonical `ubuntu:` simplestreams).|
| `lxd_image_protocol`              | `simplestreams`                               | Remote protocol.                                     |
| `lxd_image_alias`                 | `noble`                                       | LTS codename alias on the Canonical remote (24.04).  |
| `auth_helper_listen_address`      | `{{ auth_helper_ip }}` (10.50.0.5)            | Static IP on `lxdbr-ci`.                             |
| `auth_helper_listen_port`         | `{{ auth_helper_port }}` (8080)               | Bind port published by Docker.                       |
| `auth_helper_bridge`              | `{{ ci_bridge_name }}` (lxdbr-ci)             | LXD bridge to attach to.                             |
| `auth_helper_host_key_path`       | `/etc/ci-fleet/gh-app.pem`                    | Host path to the App `.pem`.                         |
| `auth_helper_container_key_path`  | `/app/keys/gh-app.pem`                        | Path inside the container.                           |
| `auth_helper_source_dir`          | `{{ playbook_dir }}/../../auth-helper`        | Repo `auth-helper/` directory (image build context). |
| `auth_helper_image_tag`           | `ci-fleet/auth-helper:local`                  | Docker image tag inside the LXC.                     |
| `auth_helper_app_id`              | `{{ github_app_id }}`                         | App ID — pulled from vault via vars.yml.             |
| `auth_helper_installation_id`     | `{{ github_installation_id }}`                | Installation ID — vault.                             |
| `auth_helper_org_name`            | `{{ github_org_name }}`                       | Org slug — vault.                                    |
| `auth_helper_health_url`          | `http://<addr>:<port>/healthz`                | URL polled to determine readiness.                   |
| `auth_helper_health_retries`      | `12`                                          | Health-check attempts.                               |
| `auth_helper_health_delay`        | `5`                                           | Seconds between attempts.                            |

## Dependencies

- `community.general` (lxd_container module).
- LXD installed on the host with bridge `lxdbr-ci` already up (created
  by the `lxd_bridge` role in Phase 4 — until then operators create it
  manually; see `docs/operations/vault-setup.md`).
- `/etc/ci-fleet/gh-app.pem` present on the host, mode 0600, owned by
  root.

## Example

```yaml
- name: Auth-helper service
  hosts: app1
  connection: local
  become: true
  tags: [auth-helper]
  roles:
    - role: github_app_auth
```

The role expects `github_app_id`, `github_installation_id`, and
`github_org_name` to be defined — typically via
`inventory/production/group_vars/all/vars.yml` referencing
`vault.yml`.

## Status

Phase 1 — implemented.
