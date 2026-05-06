# Disaster recovery

The fleet is stateless by design. Recovery is "rebuild from the repo."

## What survives a host failure

| Asset                          | Where it survives                                      |
|--------------------------------|--------------------------------------------------------|
| Ansible code, ADRs, scripts    | Git remote.                                            |
| GitHub App identity            | GitHub. The App outlives the host.                     |
| GitHub App private key         | Operator's age-vaulted backup + the repo vault file.   |
| Inventory & group_vars         | Git remote.                                            |
| Grafana dashboards             | Git remote (`observability/grafana/dashboards/`).      |
| Prometheus scrape configs      | Git remote.                                            |
| In-flight CI jobs              | Lost (re-run by GitHub on next push, or manually).     |
| Turborepo cache contents       | Lost. Cache is a perf optimization, not a source of truth. |

Nothing in the fleet is the source of truth for anything that matters.

## Full rebuild from a fresh `app-1`

Assumes a freshly installed Ubuntu host with SSH access for the operator.

### 1. Install LXD + base prerequisites

```bash
ssh app-1
sudo snap install lxd
sudo lxd init --auto
sudo apt update && sudo apt install -y python3 python3-pip nftables
```

### 2. From the operator workstation, clone and bootstrap

```bash
git clone <repo-url> ci-fleet
cd ci-fleet
ansible-galaxy install -r ansible/requirements.yml

# Sanity check.
ansible -i ansible/inventory/production all -m ping
```

### 3. Bootstrap the host

```bash
ansible-playbook -i ansible/inventory/production ansible/playbooks/bootstrap.yml
```

Installs the LXD bridge `lxdbr-ci`, applies nftables rules, prepares
storage, installs base packages.

### 4. Restore the GitHub App key

The encrypted `vault.yml` is excluded from git (see `.gitignore`); each
operator keeps a copy locally, sealed with `ansible-vault` and unlocked
via their age identity. If you have your copy, drop it at
`ansible/inventory/production/group_vars/all/vault.yml`. The age private
key on the operator workstation is what unlocks it; it is *not* in the
repo.

If the operator key is also lost: generate a new App key in GitHub,
re-vault, commit. (See [rotating-app-key.md](rotating-app-key.md) — it's
the same flow.)

### 5. Apply the full site

```bash
ansible-playbook -i ansible/inventory/production ansible/playbooks/site.yml
```

Bring-up order is encoded in the playbook: bridge & nftables first, then
auth-helper, then turbo-cache, then runners, then exporters.

### 6. Verify

```bash
# Auth-helper healthy.
ssh app-1 -- 'curl -fsS http://10.50.0.5:8080/healthz'

# Network isolation enforced.
./scripts/verify-isolation.sh

# Runners registered.
curl -fsS http://10.50.0.5:8080/runners | jq '. | length'
```

In GitHub: confirm runners appear in the runner group.

### 7. Trigger a test workflow

Push a no-op commit to a small repo with `runs-on: [self-hosted, app1,
light]`. Confirm the job picks up and completes within ~30 seconds.

## Partial failure scenarios

### Auth-helper container destroyed

```bash
ansible-playbook -i ansible/inventory/production ansible/playbooks/site.yml --tags auth-helper
```

The fleet drains during the rebuild (≤ 1 minute). In-flight jobs
complete; new ones queue. Once auth-helper is back, runners re-register
on their next ephemeral cycle.

### Single runner permanently broken

```bash
./scripts/nuke-runner.sh ci-light-3
ansible-playbook -i ansible/inventory/production ansible/playbooks/runners.yml
```

### Storage pool corrupted

LXD storage holds only ephemeral runner state. Recreate:

```bash
ssh app-1 -- 'sudo lxc storage delete default'
ansible-playbook -i ansible/inventory/production ansible/playbooks/bootstrap.yml --tags storage
ansible-playbook -i ansible/inventory/production ansible/playbooks/site.yml
```

### Grafana lost its dashboards

They're committed as JSON. Re-run the observability playbook:

```bash
ansible-playbook -i ansible/inventory/production ansible/playbooks/observability.yml
```

## What we don't have (yet)

- Off-site backup of the host's OS disk. The repo is the IaC and the
  GitHub App is the identity, but if `app-1` itself is gone, you're
  rebuilding on whatever host you can find. That's fine because *nothing
  on the host is irreplaceable*. If we ever store something irreplaceable
  here (we won't, by design), this section needs a backup plan.
- Multi-host failover. Out of scope for v1. A second host running the
  same playbooks would work; orchestrating active-active is a separate
  conversation.

## Drill cadence

Once the fleet is in production, run a partial recovery drill quarterly:

1. Pick a runner, nuke it, watch it come back.
2. Stop auth-helper, watch the fleet drain, restart it, watch it
   recover.

Full host rebuild drills annually (or whenever the host is being
reinstalled for unrelated reasons).
