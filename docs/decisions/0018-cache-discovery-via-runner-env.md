# 0018 — runners discover the cache via the runner agent's .env file

- **Status:** accepted
- **Date:** 2026-04-28
- **Amended:** 2026-04-28 (mechanism corrected: .env file, not systemd
  Environment=, after a Phase 6 finalization gotcha — see "Diagnostic
  chain" below)

## Context

ADR-0017 stands up an nginx caching proxy at `10.50.0.20:300{1,2,3}`
and gates runner→cache traffic through `nftables_ci`'s services
allowlist. What's left is the smaller-but-not-trivial question of
how each runner's tooling — `npm`, `pip`, `dockerd` — actually
*finds* the cache and routes its requests through it.

Three approaches handle this:

1. **DNS-based.** Run an internal resolver on the bridge (or the host),
   point a record like `npm.cache.local` at `10.50.0.20:3001`,
   configure tooling globally to use that URL. Maps cleanly onto
   how production package mirrors typically advertise themselves.
2. **Per-runner environment variables.** The runner's systemd unit
   exports `NPM_CONFIG_REGISTRY=…`, `PIP_INDEX_URL=…`, etc.
   Every job step on that runner inherits the env vars without
   knowing they exist; tooling picks them up automatically.
3. **Per-workflow configuration.** Each `.github/workflows/*.yml`
   sets the registry URL explicitly (e.g.
   `npm config set registry http://10.50.0.20:3001`,
   `pip install --index-url …`).

Each ecosystem also has a separate config surface for the cache it
cares about. npm reads `NPM_CONFIG_REGISTRY` (or a `.npmrc` file).
pip reads `PIP_INDEX_URL` + `PIP_TRUSTED_HOST` (or `pip.conf`).
Docker is the awkward one — `dockerd` does *not* read environment
variables for `registry-mirrors`; it reads `/etc/docker/daemon.json`
and requires a daemon restart to pick up changes.

## Decision

Render `NPM_CONFIG_REGISTRY`, `PIP_INDEX_URL`, and `PIP_TRUSTED_HOST`
into `<runner_install_dir>/.env` (the runner agent's documented
per-job environment file), via the `github_runner` role's
`templates/runner.env.j2`. The runner agent reads this file on each
job spawn and exports each line into the per-job subprocess
environment, where `npm install` / `pip install` actually run. For
Docker, render `/etc/docker/daemon.json` inside heavy runners with
`registry-mirrors` and `insecure-registries` pointing at
`10.50.0.20:3003`, and restart `dockerd` when the file changes (the
role's `Restart docker if daemon.json changed` task).

The runner is the right scope for both:

- Every job on the runner inherits the cache configuration without
  the workflow having to know it exists.
- Workflows that need to bypass the cache (testing upstream,
  debugging) can override the env vars in their own steps; per-step
  `env:` overrides win over what the agent imports from `.env`.
- One configuration surface (the `github_runner` role) covers both
  npm/pip and Docker, even though the underlying mechanisms differ
  (`.env` file vs `daemon.json` + restart).

## Consequences

### Positive

- **Zero workflow changes.** Existing workflows that do `npm install`
  or `pip install` automatically pick up the cache after the next
  runner restart. No "cache opt-in" per workflow.
- **One source of truth per runner.** The runner's `.env` file (and
  daemon.json on heavy runners) is the only place these URLs are
  configured. Bumping a port number is an inventory edit + role
  re-apply.
- **Per-step override is a real escape hatch.** A workflow step
  that exports `NPM_CONFIG_REGISTRY=https://registry.npmjs.org` for
  itself bypasses the cache without touching anyone else. Useful for
  reproducing upstream-only bugs.
- **Discoverable on the runner.** Operators inspecting a runner can
  `cat /opt/actions-runner/.env` to see exactly what every job
  inherits; no out-of-band knowledge required.

### Negative

- **The `.env` file is owned by the role, not by `config.sh`.** The
  runner agent's own `config.sh` writes a one-line `LANG=C.UTF-8`
  during registration; our template overwrites the file with that
  same line plus the cache vars. If a future runner release adds
  more default lines to `.env`, the role's template must learn about
  them or they'll be lost on the next apply. Locked to the runner
  version pinned in `defaults/main.yml`; a release bump that touches
  `.env` is a deliberate template update.
- **Docker requires a daemon restart on config change.** Bumping a
  port number requires re-applying the runners playbook, which
  rewrites `daemon.json` and restarts `dockerd` inside each heavy
  runner. The role gates the restart on file content change, so
  re-applies that don't move the file are no-ops; only an actual
  change incurs the restart.
- **The cache becomes a soft SPOF for npm and pip.** If turbo-cache
  is unreachable, npm and pip *do not* gracefully fall back to
  upstream — they treat the configured registry as authoritative
  and fail the install. Mitigated by the cache LXC's systemd
  supervisor (Restart=always on the auth-helper-style host unit, to
  be added in Phase 6.x) and by the `proxy_cache_use_stale`
  directive that keeps serving from cache when *upstream* is
  unreachable. A truly absent cache LXC is a fleet-wide
  break — the failure-mode trade-off we accept; the alternative is a
  more complex client-side fallback that the npm/pip CLIs simply do
  not implement.
- **dockerd is more forgiving here.** Per the Docker docs,
  `registry-mirrors` is best-effort: if the mirror cannot satisfy
  a pull, dockerd transparently falls back to upstream. So a cache
  outage slows but does not break Docker pulls — the asymmetry with
  npm/pip is documented in `RUNBOOK.md` ("Recover from turbo-cache
  down").

### Neutral

- **Per-workflow override beats unit-level Environment.** GitHub
  Actions sets environment per-step on top of the runner's inherited
  env, so a workflow can always opt out. This is the same precedence
  we want.
- **DNS would not have helped.** Even with `npm.cache.local`
  resolving correctly, npm/pip/dockerd still need to be *told* to
  use that URL — `NPM_CONFIG_REGISTRY` etc. or a per-runner
  `.npmrc`/`pip.conf`. DNS just changes the URL spelling, not the
  configuration burden. We'd still be writing the same
  `Environment=` lines, against a less-portable name.

## Alternatives considered

### Option A — internal DNS (`npm.cache.local` → 10.50.0.20:3001)

Add a resolver on the bridge or the host, point per-registry
hostnames at the cache, configure tooling to use those names.
Rejected: solves a problem we don't have (we have one cache, not a
fleet of regional caches that move IP) and adds an operational
component (the resolver itself) for no real benefit. Tooling still
needs to be told to use the URL — the resolver only changes how the
URL is *spelled*, not whether config is required.

### Option B — per-workflow configuration

Each `.github/workflows/*.yml` sets the registry URL in its own
`steps`. Rejected: every workflow has to know about the cache. Easy
to forget; new workflows silently bypass. Configuration drifts as
workflows are copy-pasted. The cache becomes opt-in instead of
default.

### Option C — global tooling config baked into the runner LXC image

Drop a `/etc/npmrc` / `/etc/pip.conf` / `~/.npmrc` into the runner
during deploy, with the cache URL hard-coded. Rejected: same outcome
as env vars, but split across more files and hidden from
`systemctl show`. The env-var approach keeps everything in one
unit-file render path.

### Option D — npm's HTTP_PROXY / HTTPS_PROXY env vars

Set `HTTP_PROXY=http://10.50.0.20:3001` so the runner's *entire*
HTTP traffic routes through nginx. Rejected: too coarse — would
proxy `api.github.com`, package metadata-only requests for tools
that don't use the proxy_cache directives, and any other HTTP the
runner does. Per-tool registry config is the precise knob.

## Diagnostic chain (Phase 6 finalization)

The first cut of this ADR put the cache vars on the
`github-runner.service` systemd unit as `Environment=` directives.
The `turbo-cache-verify` workflow failed on app-1 with:

```
FAIL: NPM_CONFIG_REGISTRY not set
```

`systemctl show github-runner` on the runner LXC confirmed
`Environment=NPM_CONFIG_REGISTRY=…` was set on the unit. But
`echo $NPM_CONFIG_REGISTRY` from inside a workflow step came back
empty. The runner agent process inherited the var from systemd; the
per-job subprocess that ran the workflow step did not.

The actions-runner agent does **not** propagate arbitrary host env
vars into the job environment by default. The supported propagation
point is `<RUNNER_INSTALL_DIR>/.env`: a flat `KEY=VALUE` file the
agent reads on each job spawn and exports into the job. On a fresh
registration, `config.sh` populates this file with a single
`LANG=C.UTF-8` line — and on app-1, that's exactly what we found:

```
$ lxc exec runner-light-01 -- cat /opt/actions-runner/.env
LANG=C.UTF-8
```

Cache vars weren't in `.env`, hence not visible to jobs.

The fix was to render `.env` from the role with `LANG=C.UTF-8` plus
the three cache vars, push it into the LXC, and remove the cache
vars from the systemd unit (where they were doing nothing useful).
The systemd `Environment=` lines for `RUNNER_*` and `AUTH_HELPER_URL`
remain — those are read by `lifecycle.sh`, not by the job, so the
unit is the right surface for them.

**Lesson:** "set it on the systemd unit" is a reflex that works for
service-process env, but anything that needs to reach a workflow
step's subprocess has to flow through whatever propagation the
runner agent itself implements. Read the agent docs for that
propagation point, don't assume Linux env-inheritance covers it.

## References

- ADR-0017 — turbo-cache architecture (the cache this ADR's runners
  discover).
- ADR-0014 — bridge split + services allowlist (the network path
  the runner→cache traffic takes).
- npm config: <https://docs.npmjs.com/cli/v10/using-npm/config>
- pip env vars:
  <https://pip.pypa.io/en/stable/topics/configuration/#environment-variables>
- Docker daemon.json: <https://docs.docker.com/engine/reference/commandline/dockerd/#daemon-configuration-file>
