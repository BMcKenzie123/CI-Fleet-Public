# 0002 — Ephemeral runners by default

- **Status:** accepted
- **Date:** 2026-04-27

## Context

The fleet runs as LXD containers on `app-1`, alongside production
services that include Postgres at `10.0.0.2`. Job code is hostile by
default — third-party actions, PR contributors' scripts, npm/pip
postinstall hooks, anything `actions/checkout` pulls in. Any state
that survives a job is a path for the next attacker, and "next
attacker" can simply be the next PR.

We also can't afford the operational tax of a stateful fleet: with one
operator, "works on my runner" flakiness from leftover deps or mutated
PATH burns hours that should be going toward Phase 2+. The prior pain
that motivated this whole effort — burning out the org's
GitHub-hosted Actions minutes on routine builds — already proved we
can't tolerate flaky CI; switching to self-hosted with the same
flakiness profile would be a regression.

Two modes the runner agent supports:

1. **Persistent:** register once, accept many jobs, retain workspace and
   any state between jobs.
2. **Ephemeral** (`--ephemeral` flag): register, accept exactly one job,
   deregister, exit.

## Decision

All runners use `--ephemeral`. After each job:

- GitHub deregisters the runner automatically.
- The runner process exits.
- A systemd `ExecStopPost` recycles the LXD container's writable layer
  before the unit restarts.
- The unit restarts, calls auth-helper for a fresh registration token,
  and re-registers as a new runner.

Combined: no state — process, filesystem, or registration — survives a job.

## Consequences

### Positive

- "Works on my runner" failures collapse to zero. Every job sees the same
  clean environment.
- Threat model T4 (persistent backdoor) is eliminated by construction.
- Per-job blast radius is bounded by one job's runtime.
- Capacity scaling is decoupled from job count: just keep `N` runners
  ready; ephemeral lifecycle handles the rest.

### Negative

- Each job pays a registration cost (~3-5 seconds: container recycle, fetch
  token from auth-helper, run `config.sh`). Acceptable.
- Auth-helper is now on the hot path. If it goes down, the fleet drains
  to zero within one job-cycle. Mitigated by a Grafana alert and a
  systemd restart policy.
- More API calls to GitHub. Well within rate limits at our fleet size,
  but worth noting.

### Neutral

- Workspace caching (e.g., `actions/cache`) becomes more important since
  there's no "warm" runner with prior dependencies. Turborepo cache
  (`turbo-cache` LXC) covers monorepo builds; `actions/cache` covers
  per-job package caches.

## Alternatives considered

### Option A — Persistent runners with per-job workspace cleanup

Run a `pre-job` hook that wipes `_work/` between jobs. Cheaper, but only
covers the workspace — env mutations, cron entries, `~/.bashrc`, kernel
keyrings, etc. all survive. Half-measure that fails the threat model.

### Option B — Hybrid: pool of persistent runners, with ephemeral spillover

Persistent for trusted internal CI, ephemeral for PR runs from external
contributors. Adds dispatch logic and a second runner class to maintain.
Not worth the complexity at our scale.

## References

- GitHub docs on ephemeral runners:
  <https://docs.github.com/en/actions/hosting-your-own-runners/managing-self-hosted-runners/autoscaling-with-self-hosted-runners#using-ephemeral-runners-for-autoscaling>
