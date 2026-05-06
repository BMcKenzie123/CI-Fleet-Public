# `github_runner`

Deploys a single ephemeral GitHub Actions runner. The role ensures the
LXD container, installs the pinned actions-runner binary (with SHA256
verification), drops a `lifecycle.sh` script that calls auth-helper for
a fresh registration token at every (re)start, and supervises the agent
via a systemd unit inside the LXC.

The runner registers as `--ephemeral`: GitHub deregisters it after one
job, the agent exits, systemd restarts the unit, and the lifecycle
script re-registers with a new token. See ADR-0002 for the lifecycle
rationale and ADR-0012 for the systemd-only supervision choice.

## Variables

| Variable                  | Default                                              | Description                                  |
|---------------------------|------------------------------------------------------|----------------------------------------------|
| `runner_name`             | `runner-light-01`                                    | LXC container name; also the GitHub runner name. |
| `runner_profile`          | `ci-light`                                           | Substrate-declared LXD profile to attach.    |
| `runner_profiles`         | `[default, {{ runner_profile }}]`                    | Full profile stack applied to the container. |
| `runner_needs_docker`     | `true` if `runner_profile == 'ci-heavy'`, else `false` | Install Docker engine inside the LXC and add `runner_user` to the `docker` group. |
| `runner_labels`           | `self-hosted,linux,app1,light`                       | Comma-separated runner labels.               |
| `runner_runnergroup`      | `Default`                                            | Org runner group name.                       |
| `runner_org_url`          | `https://github.com/{{ github_org }}`                | Org URL passed to `./config.sh --url`.       |
| `runner_auth_helper_url`  | `http://{{ auth_helper_ip }}:{{ auth_helper_port }}` | Where lifecycle.sh fetches reg tokens.       |
| `runner_npm_registry_url` | `http://{{ turbo_cache_ip }}:{{ turbo_cache_npm_port }}`        | Cache URL exported as `NPM_CONFIG_REGISTRY`. |
| `runner_pip_index_url`    | `http://{{ turbo_cache_ip }}:{{ turbo_cache_pypi_port }}/simple/` | Cache URL exported as `PIP_INDEX_URL`.       |
| `runner_pip_trusted_host` | `{{ turbo_cache_ip }}`                                          | Exported as `PIP_TRUSTED_HOST` to allow HTTP. |
| `runner_actions_version`  | `{{ runner_version }}`                               | Pinned release; sourced from `group_vars/all/vars.yml`. |
| `runner_actions_sha256`   | `{{ runner_sha256 }}`                                | SHA256 of the linux-x64 tarball.             |
| `runner_install_dir`      | `/opt/actions-runner`                                | Install path inside the container.           |
| `runner_lifecycle_script` | `/opt/runner/lifecycle.sh`                           | Bind-mounted entrypoint for the systemd unit. |
| `runner_user`             | `runner`                                             | Service user inside the container.           |
| `runner_systemd_unit`     | `github-runner.service`                              | Unit name inside the container.              |

## Bumping the actions-runner version

The runner version and tarball SHA256 are pinned together in
`ansible/inventory/production/group_vars/all/vars.yml`
(`runner_version` / `runner_sha256`). Both must be updated in the
same commit; the role refuses to extract a tarball whose hash
doesn't match the pinned value.

Procedure:

1. Pick the new release from
   <https://github.com/actions/runner/releases>.
2. Download the `actions-runner-linux-x64-<version>.tar.gz` asset
   and compute its hash:
   `sha256sum actions-runner-linux-x64-<version>.tar.gz`.
3. Cross-reference the hash against the values listed on the
   GitHub release notes page before trusting it.
4. Update **both** `runner_version` and `runner_sha256` in
   `group_vars/all/vars.yml` and commit them together. Never one
   without the other.

> **Security tripwire.** The SHA256 check is the only line standing
> between "the role downloads from `github.com/actions/runner/releases`"
> and "a malicious replacement of that asset runs as the runner user"
> (see SECURITY.md threat T8). If the verify task ever fails, do
> **NOT** "fix" it by editing the hash to match what was downloaded.
> Investigate why the artifact changed first — bad hash means either
> the upstream release was re-rolled or the asset was tampered with
> in transit.

## Dependencies

- The `lxd-substrate.yml` playbook must have been applied so that
  `runner_profile` exists.
- The `github_app_auth` playbook must have produced a healthy
  auth-helper at `runner_auth_helper_url` (the role does not enforce
  this directly; `runners.yml` runs after `auth-helper.yml` in
  `site.yml`).

## Example

```yaml
- name: Deploy a light runner
  ansible.builtin.include_role:
    name: github_runner
  vars:
    runner_name: runner-light-01
    runner_profile: ci-light
    runner_labels: "self-hosted,linux,app1,light"

- name: Deploy a heavy runner (Docker-in-LXD)
  ansible.builtin.include_role:
    name: github_runner
  vars:
    runner_name: runner-heavy-01
    runner_profile: ci-heavy
    runner_labels: "self-hosted,linux,app1,heavy,docker"
    # runner_needs_docker defaults to true for ci-heavy; the role
    # installs docker-ce inside the LXC and adds the runner user to
    # the docker group.
```

## Verification

After apply:

```bash
# Container running on the CI bridge:
lxc list runner-01

# systemd unit active inside the container:
lxc exec runner-01 -- systemctl status github-runner

# Runner registered with GitHub:
# Browse https://github.com/organizations/<org>/settings/actions/runners
# or use scripts/runner-status.sh.
```

The runner is "ready" when `journalctl -u github-runner` inside the LXC
shows `Listening for Jobs` — the role waits for that line before
returning success.
