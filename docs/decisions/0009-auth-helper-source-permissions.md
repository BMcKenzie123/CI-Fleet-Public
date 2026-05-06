# 0009 — auth-helper source must be world-readable on the operator host

- **Status:** accepted
- **Date:** 2026-04-27

## Context

The `github_app_auth` role builds the auth-helper Docker image *inside*
an unprivileged LXD container, against the `auth-helper/` source tree
bind-mounted from the operator's host (typically `~/code/ci-fleet/`).

LXD's default user-namespacing maps the operator's host UID
(`uid=1000`, the human running `ansible-playbook`) to `nobody:nogroup`
inside the auth-helper LXC. The role already pins `raw.idmap: "both 0 0"`
for the LXC, but that only maps host UID 0 to container UID 0 — the
operator's live UID is not in the map, by design. The result is that
files owned by the operator and not world-readable show up inside the
container as `nobody:nogroup` with the same byte-for-byte mode bits,
and Docker BuildKit (which runs as root inside the LXC, mapped via the
single-line idmap) can't open them: it sees a file owned by some other
UID with `0640` and bails.

This bit during Phase 1 verification on `app-1`. The first
`ansible-playbook auth-helper.yml` failed at the build step with a
permission error reading the bind-mounted source. Manually running
`chmod -R o+rX ~/code/ci-fleet/auth-helper` before re-running the
playbook fixed it and the rest of the deploy worked end-to-end. We
want the role to do that itself rather than rely on the operator
remembering, since a fresh clone with default umask `0022` only gives
group/world `r-x` on directories and `r--` on files for repos checked
out into a group-restricted home — and not all operator setups satisfy
that.

The auth-helper source is in the public `bmckenziedev/ci-fleet` repo.
The actual secret — the GitHub App private key at
`/etc/ci-fleet/gh-app.pem` — is `0600 root:root` on the host and
reaches the LXC through the existing one-line `raw.idmap` (root → root
only).

## Decision

Add a `file:` task to the `github_app_auth` role, run before the
"Build auth-helper image inside the container" step, that recursively
sets the source tree to `u=rwX,g=rX,o=rX` (`0755` on directories,
`0644` on files; existing executable bits preserved via the `X`
permission). The task targets `auth_helper_source_dir`, which already
defaults to `{{ playbook_dir }}/../../auth-helper`.

We do **not** extend `raw.idmap` to cover the operator's live UID.

## Consequences

### Positive

- A fresh clone deploys auth-helper end-to-end with no manual chmod.
- Idempotent: re-runs are no-ops once the tree is at the target mode.
- Threat-model boundary stays exactly where it was: the secret is
  still `0600 root:root`, still mapped via `raw.idmap "both 0 0"`,
  still unreachable from any non-auth-helper LXC.

### Negative

- The auth-helper source tree on the operator workstation is
  world-readable. Acceptable: the same bytes are public on
  `github.com/bmckenziedev/ci-fleet`. World-read does not weaken the
  posture of any other file under the operator's home — the task is
  scoped to the role's own source dir.

### Neutral

- Operators who keep the repo on a multi-tenant workstation will see
  the auth-helper subtree become group/world-readable even if their
  home directory is `0700`. The home perms still gate top-level
  traversal, so this is "world-readable if you can already enumerate
  my home", which on a properly-set-up workstation is no one.

## Alternatives considered

### Option A — `raw.idmap "both 1000 0"`

Map the operator's live host UID into the container so the original
file ownership Just Works. Rejected:

- The kernel refuses to map an active host UID into an unprivileged
  container's user namespace (LXD surfaces this as an idmap apply
  error at container start). The operator is running the playbook
  while logged in, so UID 1000 is by definition active.
- Even when it can be coaxed to work (e.g. via `subuid`/`subgid`
  edits), it's brittle: any operator with a different host UID
  breaks the role, and conflicts with any other LXC on the host
  that has overlapping idmap ranges.
- It's also a real expansion of the trust boundary for the LXC for
  no security gain — the source we're trying to read is already
  public.

### Option B — Copy source into the LXC instead of bind-mounting

Replace the `disk` device with an `ansible.builtin.copy` (or
`synchronize`) that pushes the source tree into the LXC, build from
there. Rejected for now:

- Larger diff than the chmod approach; touches container wiring, not
  just file perms.
- Slower iteration loop during role development (every source edit
  triggers a copy of the whole tree before the build).
- Worth revisiting in Phase 2 if substrate work changes the LXC
  lifecycle (e.g. ephemeral build containers). Not justified for the
  Phase 1 finalization patch.

### Option C — Container-side `chown` after bind-mount

Run `chown -R root:root /opt/auth-helper-src` inside the LXC before
`docker build`. Rejected: under LXD, an in-container `chown` on a
bind-mounted disk device writes through to the host file's ownership,
which would clobber the operator's local `git`/editor ownership of the
working tree — and would do so silently on every deploy. The host-side
`file:` task is the equivalent change made *visibly*, in the right
direction, on the right side of the boundary.

## Update (Phase 6): generalization to writeable substrate bind mounts

The auth-helper profile pins `raw.idmap: "both 0 0"` so container UID 0
maps to host UID 0 for the read-only bind-mounted GitHub App key. Phase
6 surfaced the same requirement in the *write* direction for the
`turbo-cache` profile: nginx's role pre-creates cache subdirectories
under `/var/cache/nginx/{npm,pypi,docker}`, which is the bind-mount of
`/var/lib/ci-fleet/turbo-cache` (host, `root:root 0755`). Without an
idmap, container UID 0 lands on host UID 1000000 and the `mkdir` fails
with `EACCES`; the directory shows up inside the LXC as `nobody:nogroup`
(UID 65534, the kernel's "outside my namespace" sentinel).

The fix is the same pattern: add `raw.idmap: "both 0 0"` to the
`turbo-cache` profile so container-root can write through the
bind-mount. Authority for the trade-off is the same as auth-helper:

- The container is less unprivileged than a default LXD container.
  Only host UID 0 is in the map; the operator's live UID is not (per
  Alternative A above).
- nginx itself drops to `www-data` (UID 33) after init. The elevation
  is only used during cache directory creation; the long-running
  workload does not run as container-root.
- For a workload that's nginx-as-cache, with no secrets in the cache
  directory and no nested containers (`security.nesting: "false"`),
  this is acceptable.

The pattern — `raw.idmap "both 0 0"` for substrate-managed bind mounts
the workload must read or write — is the canonical answer when a host
file or directory is `root`-owned and the LXC needs access. The
alternatives (chmod the host path open, chown inside the container,
copy instead of bind-mount) were rejected for auth-helper for the
reasons in this ADR; they fail equivalently for the cache (host-root
ownership is desirable, in-container chown writes through and clobbers
host ownership, copy defeats the persistence-across-restarts goal of
ADR-0017).

Recreation note: `raw.idmap` is a config option that takes effect at
container start with a new namespace. After the substrate apply
updates the profile, the existing `turbo-cache` LXC must be stopped
and deleted before re-running `turbo-cache.yml`; see RUNBOOK.md.

## References

- ADR-0005 (GitHub App key is the canonical asset; this ADR keeps
  that key's protections unchanged).
- ADR-0017 (turbo-cache uses nginx with persistent on-host bind mount;
  the Phase 6 update above is what makes that bind mount writeable
  from inside the unprivileged LXC).
- `SECURITY.md` § "auth-helper threat model (detailed)" → "Source vs
  key permissions".
- `ansible/roles/github_app_auth/tasks/main.yml` — the `file:` task
  this ADR codifies.
- `ansible/inventory/production/group_vars/lxd_hosts/lxd_state.yml` —
  the `turbo-cache` profile carrying the same `raw.idmap` pin as
  `auth-helper`.
