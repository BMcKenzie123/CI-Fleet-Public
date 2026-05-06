# Security

This document is the threat model and security posture for ci-fleet. It
covers what we're defending, who we're defending against, and the controls
in place.

## Trust boundaries

```
[ untrusted ]   GitHub Actions job code (third-party deps, PR contributors,
                anything `actions/checkout` pulls in)
       │
       ▼
[ semi-trusted ] runner container (ephemeral; isolated bridge)
       │
       ▼
[ trusted ]     auth-helper container (holds GitHub App private key)
[ trusted ]     host (`app-1`) — out of scope for this doc; treated as the
                root of trust
```

**Job code is hostile.** Anything inside a runner container — workflow YAML,
PR-supplied scripts, downloaded actions, npm/pip/cargo deps — must be
assumed capable of attempting privilege escalation, lateral movement, and
exfiltration.

**The host is the root of trust.** If `app-1` is compromised at the kernel
or hypervisor level, the entire model collapses. That's an accepted
boundary; protecting it is the job of host-level controls (SSH hardening,
firewall, OS patching) tracked elsewhere.

## Assets

| Asset                            | Sensitivity | Where it lives                      |
|----------------------------------|-------------|-------------------------------------|
| GitHub App private key (.pem)    | Critical    | Ansible Vault → auth-helper LXC only |
| Vault passphrase / age key       | Critical    | Operator workstation; never in repo |
| GitHub installation tokens       | High (≤1h)  | auth-helper memory only             |
| Runner registration tokens       | Low (60s)   | Runner container, transient         |
| Org repo source code             | Medium      | Runner workspace during a job       |
| CI secrets injected into jobs    | Varies      | Runner env during a single job      |

## Threat model

### T1 — Malicious job tries to reach prod

**Attack:** Workflow runs `psql -h 10.0.0.2 -U postgres ...` (the prod
Postgres) or `curl http://<host-mgmt-ip>/admin`.

**Controls:**
- nftables on host drops `lxdbr-ci → 10.0.0.2:5432` (prod Postgres),
  `lxdbr-ci → 10.0.0.0/24` (rest of prod), and `lxdbr-ci → <host
  management IPs>` in the FORWARD chain.
- Runner container has no route to those subnets at the LXD profile level
  (only `lxdbr-ci` interface attached).
- Verified by `scripts/verify-isolation.sh` from inside a runner.

**Residual risk:** Misconfigured firewall rule. Mitigated by molecule test
(Phase 7) that asserts the rule is present and effective.

### T2 — Malicious job tries to read the GitHub App key

**Attack:** Workflow scans the host filesystem, /proc, etc. for the .pem.

**Controls:**
- Key never exists on the runner container. It is mounted only into the
  auth-helper container, from a vaulted file decrypted at deploy time.
- Runners can reach auth-helper at `10.50.0.5:8080` but only over HTTP for
  the `/registration-token` endpoint. There is no endpoint that returns the
  key.
- Auth-helper does not log the key, the JWT, or the installation token.

**Residual risk:** Auth-helper service compromised (T3).

### T3 — auth-helper compromised

**Attack:** Bug in auth-helper code → attacker code execution → reads key
from disk.

**Controls:**
- Auth-helper has minimal dependencies (FastAPI + PyJWT + httpx), pinned by
  hash in `auth-helper/pyproject.toml`.
- Runs as a non-root user inside its container.
- No inbound network from outside the host (only `lxdbr-ci` clients can
  reach it).
- App permissions are scoped to **org runners + actions:read** — nothing
  else. A stolen installation token cannot read repo source, write files,
  or impersonate users.

**Residual risk:** With a stolen App key, an attacker can register hostile
runners against the org for the lifetime of the key.

**Recovery:** `scripts/rotate-app-key.sh` installs a new key on the host,
redeploys auth-helper, and verifies. The operator then revokes the old
key in the GitHub App settings. Procedure:
[docs/operations/rotating-app-key.md](docs/operations/rotating-app-key.md).

#### auth-helper threat model (detailed)

The T3 summary above captures the high-level risk; the breakdown
below is what to look at during a code review of the helper or when
investigating a suspected compromise.

**Key handling**

- The App private key lives on the host at `/etc/ci-fleet/gh-app.pem`,
  mode `0600`, owned by `root`. The path is not accessible from any
  runner container — runners attach to `lxdbr-ci`, which has no route
  to the host filesystem.
- The `github_app_auth` Ansible role attaches the file to the
  `auth-helper` LXC via an LXD `disk` device with `readonly: true`,
  and the docker container inside the LXC bind-mounts the same path
  read-only at `/app/keys/gh-app.pem`. Even with full control of the
  LXC or the docker container, an attacker cannot modify the on-host
  key.
- The auth-helper LXC sets `raw.idmap: "both 0 0"` so host UID 0 maps
  to UID 0 inside the container. This is required for the helper to
  read the host-mounted key (`root:root 0600` on host); LXD's default
  idmap shifts host UID 0 to a high unprivileged UID, which would make
  the file unreadable to both the LXC and the nested Docker container.
  The trade-off, stated honestly: the Docker container runs as root
  (no `USER` in the Dockerfile — see `auth-helper/Dockerfile` for the
  rationale), and with `raw.idmap "both 0 0"` that root maps straight
  through the LXC to host UID 0 for the in-container processes. This
  collapses the user-namespace boundary for this one LXC; defense-in-
  depth here does **not** rely on UID separation. It relies on: the
  LXC is unprivileged (no `security.privileged`, so kernel capabilities
  and devices are still constrained); the key is mounted read-only at
  every layer; the helper has no inbound reachability outside
  `lxdbr-ci`; the App's permissions are scoped to org-runners +
  `actions:read` only (T3 above); and runners themselves run in
  separate LXCs that continue to use the default idmap. The idmap
  change is scoped to the auth-helper LXC only.
- The helper reads the key on first JWT mint and caches the bytes in
  memory. The key, the signed JWT, and the installation token are
  never logged.

**Source vs key permissions**

The auth-helper LXC bind-mounts two things from the host. They have
different sensitivity, and they're protected differently:

| What                              | Sensitivity | On host                                | Inside LXC                                                      |
|-----------------------------------|-------------|----------------------------------------|-----------------------------------------------------------------|
| `auth-helper/` source tree        | Public      | World-readable (`u=rwX,g=rX,o=rX`)     | Bind-mounted at `/opt/auth-helper-src`, read by Docker BuildKit |
| `/etc/ci-fleet/gh-app.pem`        | Critical    | `0600 root:root`                       | Bind-mounted read-only at `/app/keys/gh-app.pem`                |

The source is the public ci-fleet repo — there is nothing to protect
in those bytes, and world-read on the operator workstation is fine.
World-read is required because LXD user-namespacing maps the operator
UID to `nobody:nogroup` inside the unprivileged auth-helper LXC, and
Docker BuildKit needs to read the bind-mounted build context. The
`github_app_auth` role enforces this with a `file:` task that runs
`u=rwX,g=rX,o=rX` over `auth_helper_source_dir` before the build
step, so a fresh clone (default umask 0640) deploys without manual
intervention.

The key is a different story. It's `0600 root:root` on the host and
stays that way; the only reason it's readable inside the LXC at all
is the `raw.idmap: "both 0 0"` line (one-line, root-to-root only)
that maps host UID 0 to container UID 0 for this LXC. Extending the
idmap to cover the operator's live host UID was rejected (see
ADR-0009): the kernel won't map an active host UID into an
unprivileged container's namespace, and even if it would, broadening
the mapping just to make the public source readable would be a real
security regression for no real benefit.

**Network exposure**

- The helper binds `10.50.0.5:8080` on `lxdbr-ci`. The bridge is
  internal to `app-1`; nothing outside the host can reach it.
- The host firewall (nftables, configured by `nftables` in Phase 4)
  drops `lxdbr-ci → host management IPs` and `lxdbr-ci → 10.0.0.0/24`,
  so the helper itself cannot be used as a pivot into prod.
- Outbound: the helper makes HTTPS requests to `api.github.com` only.
  No other egress is required and none is granted at the App
  permission level.

**Blast radius if compromised**

What an attacker who controls the auth-helper process can do:

1. Read the in-memory private key.
2. Mint installation tokens at will (≤1h TTL each, renewable).
3. Mint runner registration tokens (60s TTL each).
4. Register hostile runners into the org runner group, which can then
   pick up jobs from any repo configured to use that group.

What they cannot do, by design:

- Read repo source via the App — its permissions are scoped to
  runner administration; no `contents` / `code` scope is granted.
- Reach prod systems. Even with code execution, host nftables drops
  `lxdbr-ci → 10.0.0.0/24` and per-endpoint drops for prod Postgres
  and host SSH.
- Read other runners' job environment. Each runner is in its own
  unprivileged LXC; the helper has no path into them.
- Persist beyond the next deploy. The auth-helper LXC is rebuilt by
  `ansible-playbook auth-helper.yml`, which destroys any in-place
  modification.

**Recovery if compromised**

1. `sudo systemctl stop ci-fleet-auth-helper.service` — stops the
   helper. Ephemeral runners drain naturally; new runners cannot
   register until step 4 completes.
2. Revoke the App private key in the GitHub App UI. Any
   already-issued installation token continues to work for ≤1h, but
   no new ones can be minted.
3. Audit the App's installation activity (Org settings → Audit log)
   to identify hostile runner registrations; remove them via the
   App's installation page.
4. Rotate per `scripts/rotate-app-key.sh`: install the new key,
   redeploy, verify.
5. File a private vulnerability advisory documenting the incident.

### T4 — Job tries to persist across runs

**Attack:** Workflow plants a backdoor in `~/.bashrc` or `/etc/cron.d/`
hoping the next job picks it up.

**Controls:**
- Runners are `--ephemeral`: GitHub deregisters them after one job.
- The LXD container is destroyed after the unit exits and re-created from a
  clean profile on next start. No writable layer survives.

**Residual risk:** None within v1 scope. (A kernel-level exploit escaping
the container would defeat this, but that's T7.)

### T5 — Job tries to read another concurrent job's secrets

**Attack:** Two jobs run concurrently. One scans the host for the other's
env or workspace.

**Controls:**
- Each job runs in its own container with its own kernel-namespaced PID,
  network, mount, and UTS namespaces.
- Containers cannot route to each other on `lxdbr-ci` (egress-only bridge
  policy; containers reach the helper services and the internet, not peers).

**Residual risk:** Side-channel attacks (CPU cache, memory bus). Out of
scope for v1; not a meaningful concern at this scale and threat profile.

### T6 — Secrets leaked into logs / artifacts

**Attack:** Job inadvertently echoes `GITHUB_TOKEN` or a vendor key into
stdout, which gets uploaded as an artifact.

**Controls:**
- Out of scope for ci-fleet; this is a workflow-authoring concern handled
  by GitHub Actions' built-in secret masking. Documented here so it isn't
  silently assumed to be in scope.

### T7 — Container escape

**Attack:** Kernel exploit lets job code break out of the LXD container
onto the host.

**Controls:**
- LXD profiles use unprivileged containers (no `security.privileged`).
- `security.nesting` is enabled only on `ci-heavy` (needed for Docker-in-CI);
  this widens kernel surface but is a documented trade-off (ADR-0006).
- Host kernel is kept patched (host-level concern).

**Residual risk:** Zero-day kernel exploits. Mitigated by ephemeral
containers (attacker has ≤ one job's duration to act before recycle) and
network isolation (even with host access, prod is firewalled off at the L3
boundary).

### T8 — Supply-chain compromise of the runner agent

**Attack:** GitHub's Actions runner binary is replaced with a malicious
version mid-flight.

**Controls:**
- Runner binary is downloaded by SHA256 in `ansible/roles/github_runner/`.
  Hash is pinned and updated via PR (visible in diff, gated by review).

**Residual risk:** GitHub itself compromised. Out of scope.

## Secrets handling

- **Repo:** Never. `gitleaks` runs as a pre-commit hook and in CI.
- **At rest:** Ansible Vault, encrypted with an age identity. The age key
  lives on the operator workstation only.
- **In transit (deploy):** SSH from operator to `app-1`.
- **At rest on host:**
  - GitHub App `.pem`: file-mounted into `auth-helper` LXC only,
    `chmod 0400`, owned by the helper's service user.
  - Vault file decrypted to a tmpfs path during deploy, removed on
    completion.
- **In runner env:** Standard `GITHUB_TOKEN` and workflow secrets, scoped
  by GitHub Actions. ci-fleet does not inject anything additional.

## Network isolation summary

| Source         | Destination                       | Action |
|----------------|-----------------------------------|--------|
| `lxdbr-ci`     | `10.0.0.2:5432` (prod Postgres)   | drop   |
| `lxdbr-ci`     | `10.0.0.0/24` (rest of prod)      | drop   |
| `lxdbr-ci`     | host management IPs               | drop   |
| `lxdbr-ci`     | `10.50.0.5:8080` (auth-helper)    | accept |
| `lxdbr-ci`     | `10.50.0.20:3000` (turbo-cache)   | accept |
| `lxdbr-ci`     | internet (via NAT)                | accept |
| Other → runner | inbound                           | drop   |

Enforced in `ansible/roles/nftables/`. Verification:
`scripts/verify-isolation.sh`.

## Key rotation cadence

- **GitHub App key:** Rotate every 90 days, or immediately on suspicion of
  compromise. Procedure in `docs/operations/rotating-app-key.md`.
- **Vault passphrase / age key:** Rotate when an operator with access
  leaves; out of band.

## Reporting

Security issues with this repo: open a private vulnerability advisory on
GitHub. Don't file public issues for suspected vulnerabilities.
