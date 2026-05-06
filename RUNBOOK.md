# Runbook

Day-2 ops for ci-fleet. Quick lookup for common tasks; deeper procedures
live in [docs/operations/](docs/operations/).

## Inventory

- **Host:** `app-1` (LXD, nftables, Prometheus, Grafana already present).
- **Bridges:**
  - `lxdbr-ci` — `10.50.0.0/24`, services zone (auth-helper, future
    turbo-cache, future scrapers).
  - `lxdbr-runners` — `10.50.1.0/24`, runners zone (the runner LXC
    fleet only). See ADR-0014.
- **Containers:**
  - `auth-helper` — `10.50.0.5`, port 8080 (services bridge). Also
    serves `/metrics` on the same port (Phase 7).
  - `github-runner-exporter` — `10.50.0.6`, port 9200 (services
    bridge, host-only). Polls GitHub for runner state; ADR-0019.
  - `turbo-cache` — `10.50.0.20`, ports 3001 (npm), 3002 (pypi),
    3003 (docker registry mirror) on the services bridge. Also
    serves nginx-prometheus-exporter `/metrics` on port 9113
    (host-only, Phase 7).
  - `runner-light-NN` and `runner-heavy-NN` — `10.50.1.10-250` (DHCP
    on the runners bridge). Default fleet is 4 light + 2 heavy
    (Phase 4); the list lives in
    `ansible/inventory/production/group_vars/lxd_hosts/runners.yml`.
  - Every LXC runs `node_exporter` on port 9100 (host-only,
    Phase 7). Host-level `node_exporter` is **out of scope** for
    ci-fleet — the integration team's existing host monitoring
    already owns `app-1:9100`. See `docs/observability/PROMETHEUS_TARGETS.md`
    "Host metrics" for the scope boundary.
  - **Host service** `ci-fleet-autoscaler` (Phase 8b): listens on
    `127.0.0.1:9303`, mutates the light runner pool between
    `min_light` / `max_light` watermarks. Lives on the host, not
    in an LXC; ADR-0025. See "Autoscaler operations" below.
- **GitHub App:** `ci-fleet-mgr` (org settings → Developer settings →
  GitHub Apps).
- **Runner group:** `ci-fleet` (org settings → Actions → Runner groups).

## Daily checks (mostly automatic via Grafana alerts)

- Runner pool size matches expected (4 light + 2 heavy default).
- Job queue depth is not climbing.
- auth-helper and turbo-cache are up.

## Common tasks

### Fleet at a glance

```bash
./scripts/fleet-summary.sh
```

One-screen view: per-class totals, online vs busy, host-side LXC
counts. When the GitHub side and the host side disagree, drop down to
`./scripts/runner-status.sh` for the row-by-row diagnostic.

### Add, remove, or scale a runner

Runners are declared as a list in
`ansible/inventory/production/group_vars/lxd_hosts/runners.yml`. To add
one:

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

Then re-apply:

```bash
ansible-playbook -i ansible/inventory/production ansible/playbooks/runners.yml
```

Idempotent — only the new runner is created. Existing runners are
untouched. Heavy runners (`profile: ci-heavy`) automatically get Docker
installed inside the LXC; the first apply on a fresh heavy runner adds
multi-minute apt time (see "Heavy runner first-deploy latency" below).

To remove a runner: delete its entry from `runners.yml`, then run
`./scripts/nuke-runner.sh <name>` to cleanly de-register from GitHub
and destroy the LXC. Re-applying `runners.yml` after the deletion is a
no-op — the role only touches runners it's told about.

### Rotate one stuck runner without disturbing the others

`runners.yml` re-applies are per-runner: each iteration of the loop
operates on exactly one container, and the role short-circuits when
that container is already in the desired state. Safe procedure when one
runner is wedged but the rest are healthy:

```bash
# 1. De-register and destroy the bad one. Other runners keep running.
./scripts/nuke-runner.sh runner-light-03

# 2. Re-apply. The other 5 runners report 0 changed; runner-light-03
#    is rebuilt from scratch.
ansible-playbook -i ansible/inventory/production ansible/playbooks/runners.yml

# 3. Confirm fleet is whole.
./scripts/fleet-summary.sh
```

### Heavy runner first-deploy latency

The first time a heavy runner is created, the role installs `docker-ce`
inside the LXC: `apt-get update`, then ~250 MB of `docker-ce` +
`containerd.io` + `docker-buildx-plugin`. Expect 3-5 minutes per heavy
runner on a fresh deploy. Subsequent applies see Docker already
installed and skip the work entirely (the dpkg query gates the apt
run). Light runners skip Docker entirely — their substrate profile has
`security.nesting=false`, which would prevent Docker from running even
if it were installed.

### Runner sudo and trust boundary

The `runner` user inside each runner LXC has **passwordless sudo**,
configured by the `github_runner` role via `/etc/sudoers.d/runner`.
This matches how GitHub-hosted `ubuntu-latest` runners are set up and
is what most public actions assume — `sudo apt install
build-essential`, `sudo systemctl start <service>`, etc., all just
work. Without it, those workflow steps fail at the first sudo call
with `sudo: a terminal is required to read the password`.

That privilege only exists inside the runner LXC. Defense-in-depth
sits in the layers around the LXC, not in withholding sudo from a
user that already runs untrusted CI code:

- **LXC isolation** keeps the runner from reaching the host (unless
  something is explicitly bind-mounted in, which only `auth-helper`
  does — see ADR-0009).
- **Phase 5 nftables rules** (`roles/nftables`) confine the runners
  bridge so a compromised runner cannot reach prod, peer runners, or
  arbitrary destinations on the LAN.
- **Runners are ephemeral** (ADR-0002 / ADR-0012): the systemd unit
  recreates the agent after each job, so any sudo-mediated tampering
  inside the LXC is short-lived.

The full threat model and trust boundaries are written up in
[ADR-0014](docs/decisions/0014-bridge-split-for-runner-isolation.md).
If you're considering tightening this — e.g. allowlisting specific
sudo commands — read ADR-0014 first; it explains why a coarse-grained
boundary at the LXC + bridge is more defensible than trying to police
sudo inside an environment that runs arbitrary CI scripts.

To verify on a host:

```bash
lxc exec runner-light-01 -- sudo -n -l -U runner
# expected: "User runner may run the following commands ... (ALL) NOPASSWD: ALL"
```

### Inspect runner state

For a side-by-side view of GitHub's view and the host's view:

```bash
./scripts/runner-status.sh                    # all runners
./scripts/runner-status.sh runner-light-01    # one runner
```

Requires `gh` CLI authenticated (admin:org). Disagreement between the
two columns is the diagnostic — see "Remove a stuck runner" below.

To dig deeper into a specific runner:

```bash
# Container state on the host:
lxc list runner-light-01

# systemd unit + recent restarts inside the LXC:
lxc exec runner-light-01 -- systemctl status github-runner

# Full agent log (the lifecycle script logs lines prefixed
# "[lifecycle]"; the .NET runner logs the rest):
lxc exec runner-light-01 -- journalctl -u github-runner -n 200 --no-pager

# Tail in real time (handy for watching an ephemeral cycle complete):
lxc exec runner-light-01 -- journalctl -u github-runner -f
```

A healthy idle runner shows `Listening for Jobs.` in the journal. A
healthy mid-job runner shows `Running job: <name>`. After a job, the
unit exits 0 and systemd restarts it within `RestartSec=5`; the next
"Listening for Jobs" line appears 5-10 seconds later.

### Remove a stuck runner

```bash
./scripts/nuke-runner.sh runner-light-01
```

Removes the GitHub registration via `gh api`, destroys the LXD
container, and clears host-side state under
`/var/lib/ci-fleet/runners/<name>`. Idempotent: missing pieces are
treated as already-clean. Use when:

- Runner is wedged and the systemd unit inside the LXC won't recover it.
- Runner shows as offline in GitHub but the container says it's running.
- A registration left a ghost entry on GitHub after the LXC was deleted
  out-of-band.

After nuking, re-deploy with `ansible-playbook runners.yml`.

<a id="runner-agent-recovery"></a>
### Runner agent crashed/deregistered

Symptom: `CiFleetRunnerOffline` fires. The LXC is alive but GitHub
shows the runner offline. Three failure modes have been observed in
production; the diagnostic command sequence below tells them apart.

Failure modes:

1. **No `Runner.Listener` process.** The .NET runner died and
   systemd's `Restart=` did not bring it back (typically because the
   unit's `RestartSec` exhausted or the unit is in `failed` state
   pending a manual reset).
2. **`Runner.Listener` is defunct/zombie.** The process exists in
   `ps` but is in state `Z`; its parent (`run.sh`) has wedged. The
   agent does not poll GitHub from a zombie.
3. **`Runner.Listener` is healthy but GitHub-deregistered.** The
   agent is running and TCP-connected, but GitHub's server side
   removed the runner row (this happens after long idle periods,
   token rotations, or when the org-runners list is force-pruned).
   The agent will retry registration but will not succeed without
   a fresh registration token.

Diagnostic command sequence:

```bash
# 1. Is the container alive at all?
lxc info runner-light-04

# 2. systemd's view of the runner unit.
lxc exec runner-light-04 -- systemctl status github-runner

# 3. Is Runner.Listener actually present (and is it a zombie)?
lxc exec runner-light-04 -- pgrep -af Runner.Listener
lxc exec runner-light-04 -- ps -o pid,stat,cmd -C Runner.Listener
```

Recovery — `ansible-playbook ansible/playbooks/runners.yml --diff`.
The `github_runner` role is idempotent: it re-registers any runner
whose GitHub-side row is missing and is a no-op for healthy ones.
You can scope the re-run to a single runner with `--limit`:

```bash
ansible-playbook ansible/playbooks/runners.yml --diff --limit runner-light-04
```

When to escalate to a full LXC recreate (`scripts/nuke-runner.sh`
followed by `runners.yml`) instead of a simple re-register:

- Mode 2 (zombie `Runner.Listener`) where `systemctl restart
  github-runner` does not clear the zombie — usually means the LXC
  itself is wedged at the kernel level.
- Repeated re-registration loop (>3 times in 30 minutes for the
  same runner) — GitHub may be deleting the row each time, which
  points at an org-side configuration drift rather than a runner
  issue.
- Disk corruption or filesystem read-only inside the LXC — re-
  registering writes new agent state under `/home/runner/`; if
  that's gone, only a recreate is safe.

Otherwise prefer the re-register path: it preserves the LXC's
warm caches (npm/pip/cargo) and finishes in ~10 seconds versus
the 30-90 seconds of a full nuke + recreate.

### Add a GitHub App installation

When the App is first installed on the org, or when adding a second
installation (e.g. for a separate test org):

1. **Install the App**: GitHub → Org settings → GitHub Apps →
   `ci-fleet-mgr` → Configure → Install. Grant org-runner permissions
   only.
2. **Capture the IDs**: from the App's installation page, note the
   App ID (top of the App settings) and the installation ID (in the
   URL: `/installations/<id>`).
3. **Place the private key on the host**: download the `.pem` from
   the App settings, copy to `/etc/ci-fleet/gh-app.pem` on `app-1`,
   `chmod 0600`, `chown root:root`.
4. **Update the vault**:

   ```bash
   ansible-vault edit ansible/inventory/production/group_vars/all/vault.yml
   ```

   Set `vault_github_app_id`, `vault_github_installation_id`,
   `vault_github_org_name` to the new values.
5. **Deploy**:

   ```bash
   ansible-playbook ansible/playbooks/auth-helper.yml
   ```

6. **Verify** from inside an `lxdbr-ci`-attached container:

   ```bash
   ./scripts/test-auth-helper.sh
   ```

### Rotate the GitHub App key

```bash
./scripts/rotate-app-key.sh /tmp/new-key.pem
```

Generate the new key in the App UI first; both keys are valid until
you delete the old one. The script installs the new key, redeploys
auth-helper, and verifies. **You** then revoke the old key in the App
UI. Full procedure:
[docs/operations/rotating-app-key.md](docs/operations/rotating-app-key.md).
No runner downtime if done in this order.

### Recover from auth-helper down

Symptom: runners cannot register; `curl http://10.50.0.5:8080/healthz`
fails or returns `installation_valid: false` after traffic.

```bash
# 1. Is the LXC running?
lxc list auth-helper
sudo systemctl status ci-fleet-auth-helper.service

# 2. Is the docker container running inside the LXC?
lxc exec auth-helper -- docker ps

# 3. Logs from the helper itself.
lxc exec auth-helper -- docker logs --tail=200 auth-helper

# 4. Common fixes, in order of how often they apply:
sudo systemctl restart ci-fleet-auth-helper.service       # boot the LXC
lxc exec auth-helper -- docker restart auth-helper        # restart helper
ansible-playbook ansible/playbooks/auth-helper.yml        # full re-deploy
```

If `installation_valid` stays `false` after a successful restart, the
App key on disk does not match the one GitHub has — see "Rotate the
GitHub App key" above. The fleet drains gracefully: in-flight jobs
finish, but new ephemeral runners cannot register until the helper is
back.

### Disaster recovery

Host failure / full rebuild: see
[docs/operations/disaster-recovery.md](docs/operations/disaster-recovery.md).

### Apply a config change

```bash
# Validate locally first.
pre-commit run --all-files

# Dry-run.
ansible-playbook -i ansible/inventory/production ansible/playbooks/site.yml --check --diff

# Apply.
ansible-playbook -i ansible/inventory/production ansible/playbooks/site.yml
```

Roles are idempotent. Re-running with no changes should report `0 changed`.
A non-zero `changed` count on an unchanged config is a bug — file an issue.

For substrate-only changes (bridges, profiles, storage) prefer:

```bash
ansible-playbook -i ansible/inventory/production \
  ansible/playbooks/lxd-substrate.yml
```

See "Apply the LXD substrate" below.

### Update the runner binary version

1. Find the latest release on
   <https://github.com/actions/runner/releases>.
2. Update `runner_version` and `runner_sha256` in
   `ansible/roles/github_runner/defaults/main.yml`.
3. Run molecule for the role: `molecule test -s github_runner`.
4. Open a PR. CI runs lint + molecule. Merge.
5. `ansible-playbook ... runners.yml` rolls runners onto the new version
   one at a time (existing runners drain naturally on next ephemeral
   restart).

## Triage

### "Jobs are queued but not running"

1. Grafana → ci-fleet-overview → check **registered runners** count.
2. If zero: auth-helper is likely down. `ssh app-1 -- journalctl -u
   auth-helper -n 200`.
3. If non-zero but jobs still queued: check **labels match**. The job
   needs `[self-hosted, app1, light]` or `[self-hosted, app1, heavy]`.
4. Check the org runner group permissions — is the calling repo allowed?

### "Jobs run but very slowly"

1. Grafana → ci-fleet-runners → check CPU saturation per runner.
2. If pegged: too few runners for current load. Scale up (above) or move
   the job to `ci-heavy`.
3. If not pegged: slow turbo-cache or external network. Check
   `turbo-cache` container, then external connectivity.

### "auth-helper is in a crash loop"

1. `journalctl -u auth-helper -n 200` for the stack trace.
2. Common causes:
   - **Vault not decrypted on this boot:** the systemd unit reads from a
     tmpfs path that was wiped. Re-run `ansible-playbook ... auth-helper.yml`.
   - **GitHub App key revoked:** call rotates needed. See ops doc.
   - **GitHub API rate-limited / down:** check
     <https://www.githubstatus.com>.
3. The fleet drains gracefully — existing in-flight jobs complete; new
   ephemeral runners can't register. No data loss.

### "A runner is registered but never picks up jobs"

1. `lxc exec runner-light-01 -- journalctl -u github-runner -n 200`.
2. Check the runner sees the right labels in its config:
   `lxc exec runner-light-01 -- bash -c 'cat /opt/actions-runner/.runner | jq .agentName,.labels'`.
3. Confirm the runner group includes the calling repo. Org settings →
   Actions → Runner groups → Default → Repository access.

## Escalation

- Auth-helper dead and key rotation didn't fix it: page the on-call.
- Suspected secret leak: rotate immediately, then file a private
  vulnerability advisory.
- Suspected container escape: take the host offline before investigating;
  do not let the fleet keep running.

## Apply the LXD substrate

Bridges, profiles, and storage validation are now declarative. The
single source of truth is
`ansible/inventory/production/group_vars/lxd_hosts/tenants.yml`.

```bash
# Dry-run.
ansible-playbook -i ansible/inventory/production \
  ansible/playbooks/lxd-substrate.yml --check --diff

# Apply.
ansible-playbook -i ansible/inventory/production \
  ansible/playbooks/lxd-substrate.yml
```

A clean apply against an already-declared host should report `0 changed`.
A non-zero `changed` count on a fresh re-run is a bug — file an issue.

To change a bridge or profile, edit `tenants.yml`, open a PR, merge,
and re-apply. **Never** modify substrate state out-of-band on the host
(`lxc network set …`, `lxc profile edit …`); the next apply will revert
keys we manage. Workloads (auth-helper, runners) consume substrate
profiles by reference and must run *after* `lxd-substrate.yml`.

Pre-existing non-substrate resources (e.g. the `walled-garden`
container belonging to a different project) are not touched by
substrate — `tenants.yml` lists only what substrate manages.

### One-time host preparation (before substrate can run)

The substrate playbook validates rather than bootstraps. The host must
already have:

1. **LXD installed and initialised.** `snap install lxd` then
   `sudo lxd init --auto` (or interactive). The substrate's `lxd_host`
   role fails fast with a clear message if either step is missing.
2. **A `default` storage pool.** Created by `lxd init`. Substrate
   does not create pools (ADR-0010); a future `lxd_storage_create`
   phase will own that for fresh hosts.
3. **Operator user in the `lxd` group.**
   `sudo usermod -aG lxd $USER`, then log out and back in.
   `lxc list` must work without `sudo` and without prompting.

After those three steps, `ansible-playbook lxd-substrate.yml` brings
the rest of the LXD layer (bridges, profiles, UFW rules) into the
state declared in `tenants.yml`.

## Network isolation

Two firewall layers run on the host. They are deliberately separate
(see ADR-0016):

- **UFW (host-level connectivity baseline).** Per-bridge `allow
  in/out` and `route allow in/out`, owned by `lxd_bridge`
  (ADR-0011). UFW is what makes a freshly-declared bridge usable.
- **`inet ci_fleet` nftables table (workload-level isolation).**
  Per-zone deny/allow policy, owned by `nftables` (Phase 5).
  Drops runners → prod, drops runners → services-not-allow-listed,
  accepts runners → auth-helper. Peer-runner isolation is **not
  enforced today** (deferred to Phase 5.x — see ADR-0014, "Known
  limitations").

`nft list ruleset` after a substrate apply shows both — UFW's
tables (under `iptables-nft`) and `inet ci_fleet` side-by-side.

### Inspect the rules

```bash
# Workload-isolation table only.
sudo nft list table inet ci_fleet

# Everything (UFW + ci_fleet, side by side).
sudo nft list ruleset
```

A healthy `inet ci_fleet` shows, per tenant: per-CIDR drops from
the workload bridge to that tenant's `isolated_destinations`,
allow-listed accepts to that tenant's `services_allowlist`, and a
catch-all drop to the in-tenant services bridge (when the tenant
has one). Below those, a cross-tenant default-deny block lists one
drop rule per (src_bridge, dst_bridge) pair across tenants. There
is **no peer-workload drop** today on either tenant's bridge (see
ADR-0014; the limitation generalises).

### Add a thing runners need to reach on the services bridge

The single source of truth is `tenants.ci.services_allowlist` in
`group_vars/lxd_hosts/tenants.yml` — a list of
`{description, daddr, dport}` entries that the `nftables` role
reads and emits as one accept rule per entry. To open a new
endpoint:

1. Append a `{description, daddr, dport}` entry to
   `tenants.ci.services_allowlist` in
   `group_vars/lxd_hosts/tenants.yml`.
2. Re-apply substrate:

   ```bash
   ansible-playbook -i ansible/inventory/production \
     ansible/playbooks/lxd-substrate.yml --diff
   ```

3. Verify with `gh workflow run network-isolation-verify.yml`.

The role re-renders `/etc/nftables.d/ci-fleet.conf`, validates with
`nft -c -f` before placement, and applies it into the running
ruleset with `nft -f /etc/nftables.d/ci-fleet.conf`. That command
adds-or-replaces only the `inet ci_fleet` table; UFW and LXD's
runtime rules are untouched. The role deliberately does **not**
call `systemctl reload nftables` — see the Phase 5 incident note
below for why. Idempotent: a re-apply with no template change is
a no-op.

### Verify isolation end-to-end

```bash
gh workflow run network-isolation-verify.yml
gh run watch
```

The workflow runs on a runner and asserts: internet reachable,
auth-helper `/healthz` reachable, prod Postgres NOT reachable, prod
SSH NOT reachable. The peer-runner isolation step emits a
`::notice::` and skips its assertion (deferred to Phase 5.x — see
ADR-0014). A passing run is the go-signal for picking up workloads
on the fleet.

### Migrate runners onto the runners bridge (Phase 5 one-shot)

After Phase 5 substrate is applied for the first time, existing
runner LXCs still attach to `lxdbr-ci` (LXD does not migrate the
network of a running container when its parent profile changes).
Recycle them:

```bash
./scripts/phase-5-migrate-runners.sh         # ask before each runner
./scripts/phase-5-migrate-runners.sh --yes   # no prompts
```

The script nukes each runner via `nuke-runner.sh`, then re-runs
`runners.yml`. Six runners take roughly 10 minutes total. This is
not a recurring tool — once the fleet is on `lxdbr-runners`, it
stays there.

### Persistence and reboot

`nftables.service` loads `/etc/nftables.conf` on boot. `nftables`
appends `include "/etc/nftables.d/*.conf"` to that file
(idempotent), so `/etc/nftables.d/ci-fleet.conf` is loaded on host
reboot. UFW and LXD reprogram their own runtime rules after
`nftables.service` starts, so all three coexist in the live
ruleset.

> **Do not run `systemctl reload nftables` or `systemctl restart
> nftables` on this host.** Both rebuild the live ruleset from
> `/etc/nftables.conf` only, which destroys UFW's iptables-nft
> tables and LXD's NAT rules. Recovery requires `ufw enable` and
> `sudo systemctl restart snap.lxd.daemon`. To re-apply just the
> `inet ci_fleet` table, run `sudo nft -f
> /etc/nftables.d/ci-fleet.conf`, or re-run `lxd-substrate.yml`.

### Phase 5 incident: UFW + LXD NAT loss on first apply

The first real apply of `lxd-substrate.yml` after Phase 5 landed
took the host firewall and runner internet egress down silently.
Captured here so the architecture change in the finalization patch
makes sense to whoever rebuilds this host next.

**What happened.** The `nftables` role originally finished an
apply by calling `systemctl reload nftables` (via a handler). That
command rebuilds the running nftables ruleset from
`/etc/nftables.conf` + `/etc/nftables.d/*.conf` only. UFW's rules
are not in those files — UFW programs them at runtime via
`iptables-nft` into separate tables (`filter`, `nat`, `mangle`).
LXD's NAT for the bridges is also runtime-programmed, into `ip
nat`. The reload wiped both.

**What broke, in the order it was noticed.**

1. `ufw status` reported `Status: inactive`. Host firewall gone:
   SSH was open to the world, fail2ban had no rules to apply,
   per-bridge route-allow rules from `lxd_bridge` were missing.
2. Runner LXCs lost internet egress entirely. `curl github.com`
   from inside a runner timed out. The `inet ci_fleet` table was
   present and correct; the missing piece was LXD's NAT
   masquerade in `ip nat POSTROUTING`.
3. Auth-helper kept working because both runners and
   auth-helper still reached each other on `lxdbr-ci` (the
   services bridge); only egress NAT was broken.

**Recovery** (manual, one-time):

```bash
sudo ufw enable                              # reload UFW's tables
sudo systemctl restart snap.lxd.daemon       # reload LXD's NAT
sudo nft list table inet ci_fleet            # confirm ci_fleet survived
```

**The fix** (in the Phase 5 finalization patch — this branch):

- `nftables` no longer calls `systemctl reload nftables`. It
  applies its own table with `nft -f
  /etc/nftables.d/ci-fleet.conf`, which adds-or-replaces only the
  `inet ci_fleet` table and leaves UFW + LXD's runtime tables
  alone. The "Reload nftables" handler was removed entirely.
- `lxd_bridge`'s UFW activity check now parses `ufw status` for
  `Status: active` instead of trusting the systemd unit state
  (which was already in the role, but was the same failure
  pattern at a different layer — UFW on Ubuntu is a one-shot;
  the unit reports inactive even when rules are loaded).
- The peer-runner drop in `ci-fleet.conf.j2` was removed: it
  parses but never matches a packet (L2 bridged traffic doesn't
  reach the `inet` forward hook). Documented in ADR-0014, "Known
  limitations." Tracked for a Phase 5.x bridge-family rule.

**Operator action after pulling the fix.** Re-run
`ansible-playbook lxd-substrate.yml`. The reconcile is safe:
`nft -f` is idempotent against the existing table, UFW and LXD
runtime rules are untouched, and a clean re-run reports `0
changed`. **Do not** re-run `systemctl reload nftables` to "force
a refresh" — that's the trap this section exists to warn about.

## Turbo-cache (Phase 6)

The `turbo-cache` LXC at `10.50.0.20` runs nginx with three virtual
hosts that proxy and cache requests to public package registries:

| Port | Upstream                  | Cache zone                            |
|------|---------------------------|---------------------------------------|
| 3001 | `registry.npmjs.org`      | `/var/cache/nginx/npm` (≤10 GB)       |
| 3002 | `pypi.org`                | `/var/cache/nginx/pypi` (≤10 GB)      |
| 3003 | `registry-1.docker.io`    | `/var/cache/nginx/docker` (≤20 GB)    |

`/var/cache/nginx` inside the LXC is bind-mounted from
`/var/lib/ci-fleet/turbo-cache` on the host — the cache survives
container restarts, which is exactly the cost (cold cache re-warm)
this phase exists to avoid. See
[ADR-0017](docs/decisions/0017-turbo-cache-nginx-vs-specialized.md)
for the design choice and
[ADR-0018](docs/decisions/0018-cache-discovery-via-runner-env.md) for
the discovery model.

### Apply / re-apply

```bash
# Substrate must be current — the role validates the `turbo-cache`
# profile is present, and the firewall allow rules for ports 3001-3003
# come from `tenants.ci.services_allowlist` in
# group_vars/lxd_hosts/tenants.yml.
ansible-playbook -i ansible/inventory/production \
  ansible/playbooks/lxd-substrate.yml --diff

# Deploy / re-deploy the cache itself.
ansible-playbook -i ansible/inventory/production \
  ansible/playbooks/turbo-cache.yml
```

A clean re-apply reports `0 changed`. The role's last three tasks
hit `/_health` on each vhost; a failed health check fails the play.

#### When the substrate apply changes `raw.idmap` on `turbo-cache`

`raw.idmap` is applied at container start with a fresh user namespace,
not hot-attached. If `lxd-substrate.yml --diff` shows a change to the
`turbo-cache` profile's `raw.idmap` (e.g. picking up the `both 0 0`
pin from ADR-0009), the existing LXC must be recreated before
`turbo-cache.yml` will succeed — otherwise the cache subdirectory
pre-create task fails with `mkdir: cannot create directory
'/var/cache/nginx/npm': Permission denied`.

```bash
# After lxd-substrate.yml has been applied with the new idmap.
lxc stop turbo-cache
lxc delete turbo-cache

# Re-run the workload role — it will recreate the LXC with the new
# profile config and pre-create the cache subdirs successfully.
ansible-playbook -i ansible/inventory/production \
  ansible/playbooks/turbo-cache.yml --diff
```

The cache contents under `/var/lib/ci-fleet/turbo-cache` survive the
LXC delete (it's a host bind-mount); only the container is recreated.

### Inspect cache state

```bash
# Per-vhost access logs inside the LXC. X-Cache-Status appears in
# response headers (HIT / MISS / STALE / EXPIRED), not the access log
# directly — but request rate per upstream is here.
lxc exec turbo-cache -- tail -n 50 /var/log/nginx/npm.access.log
lxc exec turbo-cache -- tail -n 50 /var/log/nginx/pypi.access.log
lxc exec turbo-cache -- tail -n 50 /var/log/nginx/docker.access.log

# Check cache HIT/MISS for a known package:
curl -sI http://10.50.0.20:3001/lodash | grep -i 'x-cache-status'

# Disk used per zone:
sudo du -sh /var/lib/ci-fleet/turbo-cache/*

# nginx running config (post-template-render):
lxc exec turbo-cache -- cat /etc/nginx/sites-enabled/turbo-cache.conf
```

### Verify end-to-end

```bash
gh workflow run turbo-cache-verify.yml
gh run watch
```

The workflow runs from inside a runner and asserts: vhost
`/_health` endpoints reachable, runner exports the env vars
(`NPM_CONFIG_REGISTRY` / `PIP_INDEX_URL` / `PIP_TRUSTED_HOST`),
`npm install` reports a `HIT` on second pull, `pip install -vvv`
shows `10.50.0.20` in the resolution path, and (on a heavy runner)
`docker info` lists turbo-cache as a registry mirror plus
`docker pull hello-world` succeeds.

### Clear the cache (rare)

Only do this if you suspect the cache contains a corrupted upstream
response, or the disk budget needs to be reclaimed:

```bash
# Drain in-flight requests by stopping nginx first.
lxc exec turbo-cache -- systemctl stop nginx

# Wipe each zone (or all of them).
sudo rm -rf /var/lib/ci-fleet/turbo-cache/npm/*
sudo rm -rf /var/lib/ci-fleet/turbo-cache/pypi/*
sudo rm -rf /var/lib/ci-fleet/turbo-cache/docker/*

# Restart nginx; first runner that hits each vhost re-warms the
# zone on demand (read-through, ADR-0017).
lxc exec turbo-cache -- systemctl start nginx
```

`proxy_cache_path` recreates the zone metadata on first request, so
no nginx config change is needed.

### Add a new upstream registry

1. Reserve a port in `group_vars/all/vars.yml` (e.g.
   `turbo_cache_rubygems_port: 3004`).
2. Append a matching entry to `tenants.ci.services_allowlist` (in
   `group_vars/lxd_hosts/tenants.yml`) so the
   firewall lets runners reach the new port.
3. Add a `turbo_cache_rubygems_*` defaults block in
   `roles/turbo_cache/defaults/main.yml` and a new vhost in
   `templates/turbo-cache.conf.j2`.
4. Re-apply `lxd-substrate.yml` (firewall) then `turbo-cache.yml`
   (nginx config).
5. Add the corresponding env var (e.g. `BUNDLE_MIRROR__RUBYGEMS_ORG`)
   to the runner systemd unit and re-apply `runners.yml`.

### Recover from turbo-cache down

Symptoms differ by tool. **npm** and **pip** treat the configured
registry as authoritative and *fail* the install when the cache is
unreachable. **dockerd** treats `registry-mirrors` as best-effort
and falls back to upstream automatically — Docker pulls slow but do
not break.

```bash
# 1. Is the LXC running?
lxc list turbo-cache
lxc exec turbo-cache -- systemctl status nginx

# 2. Health-check each vhost from the host:
for port in 3001 3002 3003; do
  curl -sf --max-time 5 http://10.50.0.20:$port/_health \
    && echo "ok :$port" || echo "FAIL :$port"
done

# 3. Inspect nginx error logs for upstream failures:
lxc exec turbo-cache -- tail -n 100 /var/log/nginx/npm.error.log

# 4. Common fixes, in order of how often they apply:
lxc restart turbo-cache                                   # restart LXC
ansible-playbook ansible/playbooks/turbo-cache.yml        # full re-apply
```

If the cache is genuinely broken and a fix is far off, you can
unblock npm/pip jobs by overriding the env vars in the failing
workflows (`env: NPM_CONFIG_REGISTRY: https://registry.npmjs.org`)
or by removing the `Environment=` lines from
`/etc/systemd/system/github-runner.service` inside each runner LXC
and `systemctl daemon-reload && systemctl restart github-runner`.
The cleaner path is to fix the cache.

## Observability operations

ci-fleet exposes Prometheus-format metrics from every component
(Phase 7, ADRs 0019-0020). The monitoring team owns scrape config,
alerting, and dashboards on their side; this runbook covers
ci-fleet-side ops for the metrics endpoints themselves.

### Scope boundary: host metrics

ci-fleet does **not** deploy or operate a host-level `node_exporter`
on app-1. The integration team's existing host monitoring already
runs one on `app-1:9100` (a `bitnami/prom/node-exporter` container
with `/host/proc` + `/host/sys` mounts) — installing a competing
ci-fleet copy collides on `:9100` and bricks the role.

The `node_exporter` Ansible role's host-path branch is opt-in via
`node_exporter_install_on_host` (default `false`). When false and
target is `_host`, the role only performs idempotent cleanup of any
apt `prometheus-node-exporter` package a prior run installed.
`observability.yml` deliberately does **not** override this default.

If you suspect ci-fleet has an apt-installed `prometheus-node-exporter`
left over from a pre-fix run:

```bash
dpkg-query -W -f='${Status}\n' prometheus-node-exporter
# "install ok installed" → run observability.yml to purge it
# "no packages found" / "deinstall ok config-files" → already clean
```

The cleanup is automatic: `ansible-playbook
ansible/playbooks/observability.yml --tags host-node-exporter` will
stop the unit and `apt purge` the package. The integration team's
existing node_exporter (PID owned by their container runtime, not
apt) is untouched.

### Verify a metrics endpoint

From app-1's host network namespace (every endpoint is reachable
from there; nothing is reachable from outside without tunneling):

```bash
# auth-helper
curl -sf http://10.50.0.5:8080/metrics | grep ci_fleet_auth_helper_

# github-runner-exporter
curl -sf http://10.50.0.6:9200/metrics | grep ci_fleet_runner_

# turbo-cache nginx-prometheus-exporter
curl -sf http://10.50.0.20:9113/metrics | grep nginx_connections_active

# every LXC's node_exporter (loop the bridge IPs from
# docs/observability/file_sd_targets.json). Host node_exporter on
# app-1:9100 is owned by the integration team's existing host
# monitoring, NOT by ci-fleet — don't curl it as a ci-fleet check.
for ip in 10.50.0.5 10.50.0.6 10.50.0.20 ; do
  curl -sf "http://$ip:9100/metrics" | head -n 5
done
```

If a scrape fails, check (1) the LXC is running (`lxc list`),
(2) the systemd unit inside the LXC is active (`lxc exec <name> --
systemctl status node_exporter`), and (3) the host can reach the
LXC's bridge IP at all (`nc -zv <ip> 9100`).

### Add a new metric to auth-helper

1. Declare the new collector in
   `auth-helper/auth_helper/main.py` under `class AuthHelperMetrics`.
2. Increment / observe / set in the relevant code path (use
   `app.state.metrics`).
3. Add a test under `auth-helper/tests/test_metrics.py` that
   asserts the new series appears in `/metrics`.
4. Re-build + redeploy with `ansible-playbook
   ansible/playbooks/auth-helper.yml`.
5. Update `docs/observability/PROMETHEUS_TARGETS.md`'s metric
   reference table. **Out-of-doc metrics are invisible to the
   monitoring team.**

The same pattern applies to `github-runner-exporter`
(`runner_exporter/main.py`'s `class RunnerExporterMetrics`).

### "The monitoring team says they can't see ci-fleet metrics"

Diagnostic chain:

1. **Confirm the metrics endpoint is up** — run the curl one-liners
   above from app-1.
2. **Confirm the monitoring team's Prometheus can reach the bridge
   IPs.** If their Prometheus is on app-1, this is automatic. If
   it's elsewhere, they need a network path; see
   `docs/observability/PROMETHEUS_TARGETS.md` "Network requirements".
3. **Confirm they integrated `file_sd_targets.json`.** They should
   have copied the file into their `file_sd_configs.files`
   directory. Verify with `curl
   <prometheus>/api/v1/targets | jq '.data.activeTargets[] |
   select(.labels.job | startswith("ci-fleet"))'`.
4. **Confirm `RECOMMENDED_ALERTS.yml` is loaded.** `curl
   <prometheus>/api/v1/rules | jq` lists active rules; ci-fleet
   alerts are tagged `service: ci-fleet`.

If steps 1-2 pass and 3-4 fail, it's an integration gap on the
monitoring team's side; hand them
`docs/observability/PROMETHEUS_TARGETS.md` and ask which step they
got stuck on.

### Rotate the GitHub App key (Phase 7 update)

`scripts/rotate-app-key.sh` already handles auth-helper. With
github-runner-exporter live (Phase 7), the script must also
restart the exporter LXC so the new key is picked up. The script
was updated in Phase 7 to iterate over both consumers; if you're
on a pre-Phase-7 version, manually restart with:

```bash
sudo lxc restart auth-helper
sudo lxc restart github-runner-exporter
```

The bind-mounted key on the host is the same path
(`/etc/ci-fleet/gh-app.pem`); both LXCs see the new bytes after
restart.

### Regenerate file_sd_targets.json after a fleet change

Adding or removing a runner changes the IP set the monitoring team
needs. After a `runners.yml` apply:

```bash
ansible-playbook ansible/playbooks/observability.yml --tags prometheus-targets
```

This re-runs only the artifact-generation step; safe and fast.
The monitoring team's Prometheus picks up the new targets file via
its existing config-pipe.

## Autoscaler operations

Phase 8b adds a host-level systemd service
(`ci-fleet-autoscaler.service`) that scales the light runner pool
between watermarks. The static range `runner-light-01..04` stays
inventory-declared and is never scaled down by the autoscaler;
the dynamic range `runner-light-05..99` is autoscaler-managed.
ADR-0022 has the watermark rationale; ADR-0025 is the host-vs-LXC
placement decision.

### Apply / re-apply

```bash
ansible-playbook -i ansible/inventory/production ansible/playbooks/autoscaler.yml --diff
```

Re-applies are idempotent. The role no-ops entirely if
`tenants.ci.autoscaler.enabled` is false. The role does *not*
uninstall on `enabled: false` — bring the autoscaler down with
`systemctl stop` (see "Disable autoscaling" below).

### Vault password lifecycle for the service

The autoscaler shells out to `ansible-playbook autoscaler-create-runner.yml`,
which decrypts `group_vars/all/vault.yml`. Because the service runs
as `ci-fleet-autoscaler` (not the operator), it cannot read the
operator's `~/.config/ci-fleet/vault-pass`. The `autoscaler` role
copies the passphrase onto the host at deploy time:

```
/etc/ci-fleet/vault-pass    # 0640 root:ci-fleet-autoscaler
```

Source path is `autoscaler_vault_password_src` (defaults to the
operator's `~/.config/ci-fleet/vault-pass` per
[vault-setup.md](docs/operations/vault-setup.md)). The env file
exports `ANSIBLE_VAULT_PASSWORD_FILE=/etc/ci-fleet/vault-pass` and
`/etc/sudoers.d/ci-fleet-autoscaler` `env_keep`s it across the
sudo hop into `ansible-playbook`.

Permissions trade-off: any process running as the autoscaler user
can read the passphrase. ADR-0025 already authorises the
autoscaler to mutate the fleet, so it needs the same secrets as
an operator running `ansible-playbook`. The mode is 0640 root-
owned and group-readable by `ci-fleet-autoscaler` only — `bqmck`
and other accounts cannot read it.

To rotate after a vault rekey (see
[vault-setup.md](docs/operations/vault-setup.md)):

```bash
# Operator's local file is already updated by the rekey flow.
ansible-playbook -i ansible/inventory/production \
    ansible/playbooks/autoscaler.yml --diff --tags autoscaler
```

The role re-copies from `autoscaler_vault_password_src` and the
file-changed handler restarts `ci-fleet-autoscaler`.

Verify after a rotate or fresh deploy:

```bash
sudo stat -c '%a %U:%G %n' /etc/ci-fleet/vault-pass
# expect: 640 root:ci-fleet-autoscaler /etc/ci-fleet/vault-pass

sudo -u ci-fleet-autoscaler cat /etc/ci-fleet/vault-pass >/dev/null \
    && echo readable

sudo -u ci-fleet-autoscaler /usr/bin/sudo -n /usr/bin/ansible-playbook \
    -i /opt/ci-fleet/ansible/inventory/production \
    /opt/ci-fleet/ansible/playbooks/autoscaler-create-runner.yml \
    --check -e runner_slot=5
# expect: no "Attempting to decrypt but no vault secrets found"
```

### Disable autoscaling without changing inventory

```bash
sudo systemctl stop ci-fleet-autoscaler
sudo systemctl disable ci-fleet-autoscaler   # if the stop should survive a reboot
```

The static fleet keeps serving jobs; no scale events fire. Re-
enabling is `systemctl enable --now ci-fleet-autoscaler`.

The persisted `/var/lib/ci-fleet/autoscaler/state.json` stays in
place across stop/start, so the cooldown timers don't reset when
the loop comes back. Cooldown reset on intentional bounce: delete
the file before `start`.

### Force a scale event manually (debug)

The autoscaler's scale-up is exactly:

```bash
sudo -u ci-fleet-autoscaler /usr/bin/sudo -n /usr/bin/ansible-playbook \
    -i /opt/ci-fleet/ansible/inventory/production \
    /opt/ci-fleet/ansible/playbooks/autoscaler-create-runner.yml \
    -e autoscaler_runner_name=runner-light-05 \
    -e autoscaler_runner_profile=ci-light \
    -e autoscaler_runner_labels='self-hosted,linux,app1,light'
```

(`/etc/sudoers.d/ci-fleet-autoscaler` whitelists exactly this
command shape.) Operators can also bypass the sudoers chain and
run the playbook as root directly:

```bash
ansible-playbook -i ansible/inventory/production \
    ansible/playbooks/autoscaler-create-runner.yml \
    -e autoscaler_runner_name=runner-light-05 \
    -e autoscaler_runner_profile=ci-light \
    -e autoscaler_runner_labels='self-hosted,linux,app1,light'
```

Scale-down is `scripts/nuke-runner.sh runner-light-NN` (Phase 8b
refactored it for headless invocation; exit codes documented in
the script header).

### Debug a decision via the metrics endpoint

```bash
curl -s http://127.0.0.1:9303/metrics | grep ci_fleet_autoscaler_
```

Useful series:

- `ci_fleet_autoscaler_decisions_total{action,reason}` — every
  tick increments one of these. `action` ∈ {`no_change`,
  `scale_up`, `scale_down`, `error`}. `reason` is a stable enum
  (`watermarks_satisfied`, `idle_below_low_watermark`,
  `idle_above_high_watermark`, `in_flight`, `signal_unavailable`,
  `no_dynamic_slot_available`, `no_dynamic_idle_runner`,
  `loop_exception`).
- `ci_fleet_autoscaler_current_light_count` — observed light fleet
  size from the last poll.
- `ci_fleet_autoscaler_target_light_count` — what the autoscaler
  *would* land on after the next action; equal to current in
  steady state.
- `ci_fleet_autoscaler_in_flight_operation` — 1 while a scale
  subprocess is running.
- `ci_fleet_autoscaler_last_scale_event_timestamp_seconds` — unix
  ts of the most recent successful scale event.

For continuous tracing, watch the structured-log feed:

```bash
sudo journalctl -u ci-fleet-autoscaler -f
```

Each tick emits an `autoscaler.decision` line with `action`,
`reason`, `total`, `idle`, `busy`, and (when scaling) `target_slot`.

### Interpret state.json

```bash
sudo cat /var/lib/ci-fleet/autoscaler/state.json
```

Fields:

- `last_scale_up`, `last_scale_down` — unix ts of the most recent
  successful scale event in each direction. `null` after a fresh
  install.
- `in_flight_creations`, `in_flight_deletions` — counters that
  bump while a subprocess is running. Steady state is 0/0.
- `in_flight_started_at` — wall-clock ts the in-flight op
  started. Used by `/healthz` to flip 503 if it's been > 5 min.
- `in_flight_kind` — `"scale_up"` | `"scale_down"` | `null`.
- `pressure.scale_up_breach_since`,
  `pressure.scale_down_breach_since` — monotonic timestamps the
  watermark started being breached. `null` when the watermark is
  satisfied. Used by the asymmetric `scale_for` cooldown.

### What to do if the autoscaler is stuck mid-scale-up

Symptom: `ci_fleet_autoscaler_in_flight_operation` has been 1 for
> 5 minutes; `/healthz` returns 503; `CiFleetAutoscalerStuck` is
firing. The most likely causes are an ansible-playbook auth chain
issue (vault decryption, missing `lxc` permission for the
autoscaler user) or a half-created LXC.

1. Inspect the journal:
   ```bash
   sudo journalctl -u ci-fleet-autoscaler --since '15m ago'
   ```
   Look for the `autoscaler.scale.start` line; everything after it
   is the in-flight subprocess output.
2. Find the half-created runner:
   ```bash
   sudo lxc list | grep runner-light-
   ```
   A new runner-light-NN that's stuck `STARTING` or has no IPv4
   yet is the culprit.
3. Roll back manually:
   ```bash
   sudo ./scripts/nuke-runner.sh runner-light-NN
   ```
   The script is idempotent on partial state.
4. Reset the autoscaler's in-flight bookkeeping:
   ```bash
   sudo systemctl restart ci-fleet-autoscaler
   ```
   On restart the loop reloads `state.json`; if the persisted
   counters are non-zero but no subprocess is actually running,
   delete the file and restart again — the loop starts cold.
5. Investigate why the playbook hung (vault password file
   missing? `gh auth status` for the autoscaler user broken?
   first-deploy apt update timing out?) before re-enabling the
   service in production.

## CI Migration

Phase 9 migrates CI workflows across bmckenziedev repos from GitHub-hosted to ci-fleet self-hosted runners. The migration is per-workflow and reversible. The full guide for repo owners is at `docs/operations/CI_MIGRATION_GUIDE.md`. The operator-facing troubleshooting below covers fleet-side concerns.

### How to identify a stuck migration

The signal is queue time, not duration. A migration is stuck when jobs sit in "Queued" state on the GitHub Actions UI for longer than typical (>2 minutes for light, >5 minutes for heavy under normal load).

Check the runner exporter to see actual fleet state:

```sh
curl -s http://10.50.0.6:9200/metrics | grep -E 'ci_fleet_runner_(busy|online)'
```

If `online == busy` for the relevant runner class, the fleet is saturated — wait for jobs to drain or for the autoscaler to scale up. If `online < expected total` (e.g., expecting 4 light static runners and only seeing 2), one or more LXCs are down — `lxc list runner-light-` to find the missing ones, `lxc start <name>` to bring them back.

If queue time is high but the fleet shows idle capacity, the labels probably don't match. Double-check that the workflow's `runs-on:` is exactly `[self-hosted, linux, light]` or `[self-hosted, linux, heavy]`.

### How to roll back a workflow's runner choice

The repo owner does this from their repo, not from ci-fleet. The procedure is in `CI_MIGRATION_GUIDE.md` rollback section. From the operator's side, the only thing to do is verify the rollback PR landed: `gh run list -R bmckenziedev/<repo>` should show the next workflow run on `ubuntu-latest`. If it's still queueing on self-hosted, the PR didn't actually change the `runs-on:` value — escalate to the repo owner.

For temporary fleet-side disable (when ci-fleet itself has a problem and you want to push all consumers back to ubuntu-latest temporarily), there's no central kill switch. Each repo has to revert its own `runs-on:` values. If this becomes a repeated pattern, consider a repo-variable-driven `runs-on:` expression (see `CI_MIGRATION_GUIDE.md` "conditional fallback").

### How to provision a new repo for ci-fleet

A new bmckenziedev repo automatically inherits ci-fleet runner availability — there's no per-repo provisioning step on the fleet side. The runners advertise to the GitHub organization, and any repo in that org can target them by label.

What the new repo needs to do:

1. Confirm the org-level runner group (if any) includes the new repo. By default, runners are available org-wide; if a runner group restricts access, add the repo to the group.
2. If the workflow needs the auth-helper (rare for consumer repos), the repo's GitHub App needs the right installation. See the auth-helper docs.
3. Read `CI_MIGRATION_GUIDE.md` and pick a starter workflow to migrate.

There's no PAT setup, no per-repo secret, no fleet-side configuration change.

### What to do if multiple workflows fail post-migration

Symptoms: green builds before migration, red builds after, across multiple repos.

Triage order:

1. **Is the fleet healthy?** `curl -s http://127.0.0.1:9303/healthz` (autoscaler) and `curl -s http://10.50.0.6:9200/metrics | head -20` (runner exporter). If either is down, fix the fleet first; the workflow failures are a symptom.
2. **Did a recent ci-fleet change land?** `git log --oneline -10` in the ci-fleet repo. If a substrate or runner-image change merged recently, that's the suspect.
3. **Is it the same kind of failure across repos?** If yes, the failure mode points at the cause — e.g., all workflows failing on `apt install` suggests a network-egress regression; all failing on `docker pull` suggests turbo-cache for port 3003 is broken.
4. **If unable to root-cause within 15 minutes**, post a "ci-fleet incident" notice in the team channel and ask repo owners to revert affected workflows to `ubuntu-latest` temporarily. The fast revert is documented in `CI_MIGRATION_GUIDE.md`. Rollback restores their CI; you keep working on the fleet-side fix.

The autoscaler keeps running independently of consumer-workflow health. Don't disable it as a debugging step unless you've confirmed the autoscaler itself is the cause — disabling it just removes elasticity without fixing anything.
