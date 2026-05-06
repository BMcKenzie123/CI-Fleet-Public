# Operating the LXD substrate

The LXD substrate (bridges, profiles, storage validation, host
firewall integration) on `app-1` is declarative. The single source of
truth is
[`ansible/inventory/production/group_vars/lxd_hosts/tenants.yml`](../../ansible/inventory/production/group_vars/lxd_hosts/tenants.yml).
The substrate playbook is
[`ansible/playbooks/lxd-substrate.yml`](../../ansible/playbooks/lxd-substrate.yml).

This page is for operators. For background see
[ARCHITECTURE.md](../../ARCHITECTURE.md), ADR-0008, ADR-0010, ADR-0011.

## Daily mental model

Substrate state lives in one file. Workloads consume it by name. Each
substrate apply is `0 changed` against a stable host. Anything else
is either:

- a deliberate change (you edited `tenants.yml`); or
- drift (someone touched the host out-of-band and substrate is
  reverting their edit).

Both are visible in `--check --diff` before they happen.

## Routine: apply a substrate change

```bash
# 1. Edit tenants.yml on a feature branch.
$EDITOR ansible/inventory/production/group_vars/lxd_hosts/tenants.yml

# 2. Dry-run.
ansible-playbook -i ansible/inventory/production \
  ansible/playbooks/lxd-substrate.yml --check --diff

# 3. Open a PR. Get review for any architectural change.
# 4. Merge, then apply on app-1:
ansible-playbook -i ansible/inventory/production \
  ansible/playbooks/lxd-substrate.yml

# 5. Verify zero further changes:
ansible-playbook -i ansible/inventory/production \
  ansible/playbooks/lxd-substrate.yml
# expected: PLAY RECAP — changed=0
```

A non-zero `changed` count on step 5 is a bug — likely a
changed-on-every-run symptom in the role's diff detection. File an
issue with the role name and the task name that flagged.

## Routine: detect drift

```bash
ansible-playbook -i ansible/inventory/production \
  ansible/playbooks/lxd-substrate.yml --check --diff
```

If output is `changed=0`, host matches `tenants.yml`. If non-zero,
the diff in the output is exactly what substrate would change. Either:

- accept the host's state (update `tenants.yml` to match, PR), or
- reject the host's state (re-apply substrate to revert).

Substrate does not auto-revert on drift detection — the operator
decides which side wins.

## Routine: roll back a substrate change

`tenants.yml` is in git. Reverting is a normal git workflow:

```bash
git revert <commit-with-bad-substrate-change>
ansible-playbook -i ansible/inventory/production \
  ansible/playbooks/lxd-substrate.yml
```

For changes that LXD won't allow live (most commonly a memory shrink
on a profile in use), see the role README's
"Profile-in-use behaviour" note. The fix is: stop the affected
container, re-apply, start.

## Tags

Selective re-apply via tags:

```bash
# Just the bridges (skip host validation, profiles, storage):
ansible-playbook ... lxd-substrate.yml --tags lxd-bridge

# Just profiles (e.g. after a profile-only change):
ansible-playbook ... lxd-substrate.yml --tags lxd-profile

# Just the storage pool validation:
ansible-playbook ... lxd-substrate.yml --tags lxd-storage
```

Tags don't change ordering — `lxd_host` validation always runs first
when its tag is included, etc. — they just narrow the set of roles
applied.

## Out-of-scope: pool creation

`lxd_storage` validates pools but does not create them. Creating a
pool is dangerous in ways bridge/profile changes aren't (see
ADR-0010). Until the future `lxd_storage_create` phase lands, pool
creation is a one-time manual step. See
[adding-a-bridge.md](adding-a-bridge.md) for the comparable bridge
flow.

## Out-of-scope: pre-existing containers

The walled-garden container, `lxdbr0`, and any other LXD resource not
listed in `tenants.yml` is invisible to substrate. Substrate's
drift detection asks "does each declared resource match its
declaration", not "is everything on the host declared." That's
intentional — see ADR-0010.

## Cross-tenant verification

Phase 8a (ADR-0021) added a `bots` tenant alongside `ci`. After a
substrate apply that touches tenants, run the matrix from both
sides:

```bash
# 1. ci → bots: dropped (cross-tenant deny). Triggered by the
#    workflow; runs from a CI runner, asserts the runner cannot
#    reach the bots-bridge gateway or sampled bot IPs.
gh workflow run network-isolation-verify.yml

# 2. bots → ci: dropped. Bot LXCs aren't GitHub runners, so this
#    half is operator-run via lxc exec.
for bot in $(lxc list -c n --format=csv | grep '^bot-'); do
  lxc exec "$bot" -- bash -c \
    '! timeout 3 bash -c "echo > /dev/tcp/10.50.0.5/8080"' \
    && echo "ok: $bot cannot reach auth-helper" \
    || echo "FAIL: $bot reached auth-helper" >&2
done

# 3. host → both: succeeds (host has unfettered access to all
#    tenant bridges; cross-tenant deny is iifname/oifname-scoped
#    and the host's own egress doesn't traverse a tenant bridge).
curl -fsS --max-time 5 http://10.50.0.5:8080/healthz && echo "ok: host → ci"
# Pick any running bot LXC's IP and probe its node_exporter:
lxc list bot-01 -c 4 --format=csv | head -n1 | awk '{print $1}' | \
  xargs -I{} curl -fsS --max-time 5 http://{}:9100/metrics > /dev/null \
  && echo "ok: host → bots"
```

Any drop the workflow can't see (bot → ci) lives in the operator's
checklist. The two halves together cover the matrix: the workflow
asserts every (CI runner → bot-tenant address) drop, and the
operator script above asserts every (bot LXC → ci-tenant
address) drop. Future tenants extend this template — copy a
column.
