# Adding a runner

Adding capacity to the fleet is a config change, not a manual procedure.

## Scaling an existing class

Edit the runner list in
`ansible/inventory/production/group_vars/lxd_hosts/runners.yml`:

```yaml
runners:
  - name: runner-light-01
    profile: ci-light
    labels: "self-hosted,linux,app1,light"
  # ... existing entries ...
  - name: runner-light-05            # NEW
    profile: ci-light
    labels: "self-hosted,linux,app1,light"
```

Apply:

```bash
ansible-playbook -i ansible/inventory/production ansible/playbooks/runners.yml
```

The role iterates the list and creates the missing LXC, installs the
runner agent, and starts the systemd unit (which fetches a token from
auth-helper and registers against the org). Existing runners are not
touched — the role short-circuits when each container is already in the
desired state.

To verify:

```bash
./scripts/fleet-summary.sh
./scripts/runner-status.sh runner-light-05
```

In GitHub: Org settings → Actions → Runners → confirm the new runner
appears within ~30 seconds of playbook completion.

## Adding a brand-new class

(For example, `ci-gpu` once a GPU runner is in scope. Out of scope for
the current fleet but the procedure would look like this.)

1. Write an ADR proposing the new class — labels, resource shape, threat
   model implications.
2. Add an LXD profile to
   `ansible/inventory/production/group_vars/lxd_hosts/tenants.yml`
   under `lxd_profiles:`, then re-apply `lxd-substrate.yml`.
3. Add a runner entry referencing the new profile in
   `group_vars/lxd_hosts/runners.yml`:

   ```yaml
   runners:
     # ... existing entries ...
     - name: runner-gpu-01
       profile: ci-gpu
       labels: "self-hosted,linux,app1,gpu"
   ```
4. If the class needs Docker (or other class-specific bootstrap), set
   `runner_needs_docker: true` per-runner via `vars:` in the playbook,
   or extend the role's auto-detection in
   `ansible/roles/github_runner/defaults/main.yml`.
5. Open the PR with the ADR + substrate change + inventory change +
   molecule scenario for the new profile.

## Heavy runners and Docker-in-LXD

Heavy runners (`profile: ci-heavy`) automatically get Docker installed
inside the LXC — `runner_needs_docker` defaults to `true` for that
profile. The first apply on a fresh heavy runner adds 3-5 minutes for
the apt install of `docker-ce` + `containerd.io` + `docker-buildx-plugin`;
subsequent applies see Docker already installed and skip the work.

Light runners (`profile: ci-light`) skip Docker install entirely. The
substrate profile sets `security.nesting=false`, which would prevent
Docker from running even if installed.

## Removing a runner

```bash
# 1. De-register from GitHub and destroy the LXC.
./scripts/nuke-runner.sh runner-light-05

# 2. Delete the matching entry from runners.yml.

# 3. Re-apply (no-op for the survivors; confirms the deletion is final).
ansible-playbook -i ansible/inventory/production ansible/playbooks/runners.yml
```

Order matters: nuke first, then edit. If you edit `runners.yml` first
and re-apply without nuking, the playbook stops mentioning the deleted
runner — but its LXC and GitHub registration linger.

## Verification

After any add/scale operation:

```bash
# One-screen summary: per-class totals, online vs busy, host-side LXCs.
./scripts/fleet-summary.sh

# Row-by-row: GitHub side and LXC side, side-by-side.
./scripts/runner-status.sh
```

If the count doesn't match the inventory, check:

1. `lxc exec <runner> -- journalctl -u github-runner -n 200` on `app-1`.
2. auth-helper logs (registration failures).
3. GitHub runner group membership (org admin permissions).
