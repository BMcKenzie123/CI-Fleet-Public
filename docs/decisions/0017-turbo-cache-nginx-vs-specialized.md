# 0017 — turbo-cache uses one nginx LXC, not specialized per-registry tools

- **Status:** accepted
- **Date:** 2026-04-28

## Context

Phase 5 left the fleet with isolated runners that hit external
registries cold on every job: `npm install` reaches `npmjs.org`,
`pip install` reaches `pypi.org`, `docker pull` reaches Docker Hub.
Real-world npm install for a moderate project is 60-90 seconds of
network-bound work; multiplying that across 6 runners and an upcoming
autoscaler made cold-start latency the bottleneck before any compute
work even starts. External registry outages also pin the fleet's
availability to GitHub Actions' uptime; npm registry hiccups have
broken our builds before.

The Phase 6 brief is "stand up a shared cache that runners hit first,
falls back to upstream on miss, populates on hit." The shape of that
cache is the question.

A note on the name. "turbo-cache" was the placeholder reserved in
Phase 0 for what was originally going to be Vercel's
[Turborepo remote cache](https://turbo.build/repo/docs/core-concepts/remote-caching) —
the build-output cache for monorepo task graphs. That remains
out-of-scope for this phase: it's a workload-specific cache (only
useful for projects that use Turborepo) and it doesn't address the
infrastructure-layer problem above. We re-bind the name here to
"the cache that sits in front of public package registries"; the
LXC and the role keep the existing name.

The market for the actual problem has three families of tools:

1. **Specialized per-ecosystem proxies.**
   [Verdaccio](https://verdaccio.org/) for npm,
   [devpi](https://devpi.net/) for PyPI, the
   [official Docker registry](https://docs.docker.com/registry/) in
   pull-through mode for Docker Hub. Each handles its ecosystem's
   nuances natively (npm token-aware private package handling, devpi's
   PyPI search index integration, the Docker registry's
   content-addressable storage).
2. **Enterprise mega-tools.**
   [Sonatype Nexus](https://help.sonatype.com/repomanager3),
   [JFrog Artifactory](https://jfrog.com/artifactory/). One tool, all
   ecosystems, plus auth, replication, vuln scanning, RBAC, etc.
3. **Generic HTTP caching proxy.** nginx's `proxy_cache` module, with
   one virtual host per upstream registry. The registries themselves
   are HTTP — package tarballs are CDN-served files — so a generic
   HTTP cache covers the read path adequately.

## Decision

Ship a single nginx LXC at `10.50.0.20` on `lxdbr-ci`, with three
virtual hosts (one per upstream) listening on `3001` (npm), `3002`
(PyPI), and `3003` (Docker Hub). Each vhost has its own
`proxy_cache_path` zone backed by a host bind-mount under
`/var/lib/ci-fleet/turbo-cache/`, so cache contents survive container
restarts.

Per-vhost knobs: `proxy_cache_lock on` to prevent thundering-herd on
cold pulls, `proxy_cache_use_stale error timeout updating` so a
registry blip serves stale rather than failing builds, and
`proxy_cache_valid 200 30d` since published package versions are
immutable. Default size budget is 10 GB / 10 GB / 20 GB per zone with
`inactive=30d`; total ceiling 40 GB on a 2 TB host disk.

Specifically rejected for this phase:

- **Per-registry specialized tools** (Verdaccio + devpi + Docker
  registry). Three containers, three configs, three failure surfaces,
  three idempotency stories. Specialized features they bring (npm
  token-aware private package handling, devpi search index, etc.) are
  not needed today: we have no private npm packages and the runners
  don't search PyPI interactively.
- **Sonatype Nexus / JFrog Artifactory.** Excellent tools, vastly more
  capability than this fleet uses. Operational overhead — JVM heap
  tuning, license compliance, RBAC config, multi-GB install — is
  disproportionate to the problem.
- **Pre-populated mirror.** Scheduled job downloads "common" packages
  into the cache eagerly. Rejected: more work for marginal benefit at
  this scale; first-pull cost is paid by exactly one runner and every
  subsequent runner gets the cached copy.

## Consequences

### Positive

- **One LXC, one config, one disk.** Operational surface is the
  smallest of the three options. Re-using the auth-helper deployment
  pattern (substrate-declared profile + workload role) means no new
  shape to learn.
- **Read-through is the right semantic.** First runner to need a
  package waits the cold time; every subsequent runner gets the
  cached copy. No background warming jobs, no mirror lag, no
  "did the cron job run?" failure mode.
- **Stale-on-error is a real availability win.** When npmjs.org has
  a hiccup, the cache continues to serve 200s for previously-fetched
  versions while upstream recovers — the kind of outage that broke
  builds before now barely registers.
- **Per-port vhosts make traffic obvious.** `nft list table inet
  ci_fleet` shows `tcp dport 3001 accept` (npm), `3002` (pypi),
  `3003` (docker). Per-registry firewall rules and per-registry log
  files (`/var/log/nginx/{npm,pypi,docker}.access.log`) come for free.
- **Bandwidth cost shrinks proportionally to fleet size.** Six
  runners pulling the same `lodash@4.x` tarball pull from upstream
  once, not six times.

### Negative

- **No npm token-aware private-package support.** The cache only
  proxies the public `registry.npmjs.org`. Workflows that need
  private npm packages (e.g. `npm.pkg.github.com`) must override
  `NPM_CONFIG_REGISTRY` for those steps. Documented in RUNBOOK.md;
  not a current need.
- **No PyPI search index.** Specialized devpi indexes the
  per-package metadata for offline `pip search`. We don't run
  interactive search; CI workflows only resolve known package names.
- **Docker registry mirror is best-effort.** Docker's content-
  addressable storage and auth flows make a generic HTTP proxy a
  partial fit. dockerd treats `registry-mirrors` as best-effort —
  on misses or unsupported flows it transparently falls back to
  upstream — so we get whatever speed the proxy can give without
  introducing failure modes the upstream-only path didn't have. If
  in practice the docker mirror provides little benefit, we drop
  the docker vhost in a Phase 6.x patch and keep npm + pypi.
- **Cache poisoning blast radius.** A malicious package fetched once
  by a bad job sits cached for every subsequent runner. The
  underlying threat (malicious public packages running with runner
  privileges) is not new — same risk exists without the cache, just
  spread across runners. Mitigation: the cache only proxies the
  official public registries; runners are ephemeral and have no
  prod credentials.

### Neutral

- **HTTP only on the internal bridge.** Runners reach the cache over
  plain HTTP (no TLS); nginx speaks HTTPS to the upstream
  registries. The HTTP segment is on `lxdbr-ci`, internal to the
  host and inaccessible from prod by ADR-0014. TLS on the cache
  would add operational complexity (cert lifecycle, root CA
  distribution to runners) for no real security benefit on a
  private bridge.

## Alternatives considered

### Option A — specialized per-registry tools (Verdaccio + devpi + registry)

Run three containers, each best-of-breed for its ecosystem. Better
ecosystem fidelity (npm authentication, PyPI search, Docker
registry semantics). Rejected: 3× the operational surface for
features we don't use today, and the substrate already has a
good single-container deployment pattern that we'd have to
replicate three times.

### Option B — Sonatype Nexus / JFrog Artifactory

Production-grade, multi-format, full-featured. Rejected: heavy
JVM-based runtime, multi-GB install, license / authentication setup,
RBAC config — disproportionate to a one-host fleet. Worth revisiting
if the fleet grows beyond app-1 or starts hosting private packages.

### Option C — pre-populated mirror

Cron job pulls "common" packages on a schedule. Rejected: more code
to maintain, requires deciding what's "common," and read-through gets
us 95% of the benefit with no upfront work.

### Option D — Turborepo remote cache (the original Phase 0 plan)

Build-output cache for monorepo task graphs. Different problem
entirely (skipping `next build` re-runs across CI runs of the same
code, vs caching `npm install` artifacts). Out of scope for this
phase; revisit if a project on the fleet adopts Turborepo and the
team-wide cache hit rate is shown to matter.

## References

- ADR-0010 — substrate vs workload layering (the `turbo-cache`
  profile is substrate; this role is workload).
- ADR-0014 — bridge split (the cache lives on the services bridge,
  reached from the runners bridge through allow-listed nftables
  rules).
- ADR-0018 — runner-env-var discovery (the companion ADR for how
  runners find this cache).
- nginx `proxy_cache` reference:
  <https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_cache>
- Docker daemon registry mirrors:
  <https://docs.docker.com/docker-hub/mirror/>
