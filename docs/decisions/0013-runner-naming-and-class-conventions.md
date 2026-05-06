# 0013 — Runner naming and fleet sizing conventions

- **Status:** accepted
- **Date:** 2026-04-28

## Context

Phase 3 deployed exactly one runner, named `runner-01`, of class
`ci-light`. The single-runner shape made naming a non-decision. Phase 4
scales to a fleet of N runners across two classes (light and heavy),
which forces three small decisions that will outlive Phase 4:

1. **Naming.** Should runners carry their class in the name
   (`runner-light-01`), or share one numbering scheme
   (`runner-01`, `runner-02`, ...)? The name is what shows up in the
   GitHub Actions UI, in `lxc list`, in journal output, and in every
   triage step in the runbook.
2. **Counts.** Why 4 light + 2 heavy specifically, given the host
   budget on app-1 (8C/16T, 128 GB)?
3. **Migration.** Phase 3's `runner-01` doesn't fit either scheme; what
   happens to it?

Cross-class scheduling on GitHub is label-driven — workflows pick a
class via `runs-on: [self-hosted, app1, light|heavy]`, not by name. So
a runner's name is purely for human consumption.

## Decision

### Naming: `runner-<class>-<NN>`

Runner names are `runner-light-01`, `runner-light-02`, `runner-heavy-01`,
etc. Two-digit, zero-padded. Class is part of the name.

The same string is used for:

- The LXC container name (`lxc list runner-light-01`).
- The GitHub Actions runner name (`gh api /orgs/<org>/actions/runners`).
- The host-side state directory (`/var/lib/ci-fleet/runners/runner-light-01/`).
- Whatever entries appear in scripts, dashboards, and runbooks.

### Counts: 4 light + 2 heavy

Default fleet is 4 `ci-light` (2 vCPU / 4 GB each) plus 2 `ci-heavy`
(4 vCPU / 8 GB each). Total committed: 16 vCPU and 32 GB.

App-1 has 8 physical cores / 16 hardware threads and 128 GB RAM. CPU
is **intentionally** overcommitted by 2× — CI workloads are bursty,
not steady-state, and 100% of runners running 100%-CPU jobs at the
same instant is the unlikely worst case. RAM commitment is well
within the 128 GB budget, leaving headroom for the host OS, Postgres,
auth-helper, turbo-cache, and the existing walled-garden workload
sharing the host.

### Phase 3 migration: hard delete `runner-01`

`runner-01` does not fit the new naming scheme. Phase 4's deploy
prerequisite is one operator command:

```bash
./scripts/nuke-runner.sh runner-01
```

After that, `ansible-playbook runners.yml` creates the full
4 light + 2 heavy fleet under the new names. There is no rename path
because LXD container rename + GitHub runner re-registration is more
operations than a clean recreate, and the runner has no persistent
state worth preserving (ephemeral by design, ADR-0002).

## Consequences

### Positive

- **Class is visible everywhere.** A line of journal output that says
  `runner-light-03` tells you the resource shape without a lookup. A
  failure on `runner-heavy-01` immediately implies "Docker-in-LXD,
  4×8GB" instead of "look up its profile".
- **Class-aware scripts are easy.** `fleet-summary.sh` buckets
  containers by name prefix (`runner-light-*` vs `runner-heavy-*`)
  with `awk` — no profile lookup required. Dashboards can do the same.
- **Sizing has a defensible justification.** The 4+2 split came from
  matching the bursty-light + occasional-heavy workload distribution
  observed on the GitHub-hosted tier we replaced (ADR-0006). Numbers
  are documented so a future operator scaling up has a baseline.
- **Migration cost is one command.** `nuke-runner.sh` is idempotent
  and was written precisely for this case.

### Negative

- **Names are longer.** `runner-light-01` is 16 characters vs
  `runner-01`'s 9. Acceptable; LXD has no length issue and humans
  read the label at a glance.
- **Renumbering across classes is impossible.** If `runner-light-04`
  is removed and we want the third remaining light runner to become
  `runner-light-03`, that's a destroy-and-recreate, not a rename.
  Acceptable — runner names are not load-bearing, and ephemeral
  registration means the old name disappears from GitHub on its next
  cycle.
- **One-time disruption to Phase 3's runner-01.** A planned-and-
  documented teardown, not a regression.

### Neutral

- **Class numbers reset within a class.** `runner-light-04` exists
  but `runner-light-NN` for NN > 4 does not until we scale up. New
  classes (e.g. `runner-gpu-01`) start fresh at `01`.
- **Two-digit padding accommodates 99 runners per class** before the
  scheme needs revising. App-1 won't fit 99 light runners; this is
  about visual alignment, not capacity.

## Alternatives considered

### Option A — Generic numbering (`runner-01`, `runner-02`, ...)

What Phase 3 shipped. Simpler at single-runner scale; loses the
class-at-a-glance property at fleet scale. Forces every script and
dashboard to join runner names against profile data (or labels) to
recover the class. Rejected.

### Option B — Class-only names (`light-01`, `heavy-01`)

Drops the `runner-` prefix as redundant. Saves 7 characters but
collides with any future non-runner LXC that happens to be named
`light-*` or `heavy-*`, and loses the implicit assertion "this LXC is
a runner". Rejected; the prefix is cheap and disambiguates.

### Option C — Rename `runner-01` to `runner-light-01` in place

LXD doesn't have a single-shot container rename that preserves UID
mapping, idmap state, and bind mounts cleanly across all storage
backends; you typically `lxc copy` then `lxc delete`, which is
operationally equivalent to `nuke-runner.sh` + re-create. The
ephemeral runner has no state worth preserving (ADR-0002), so the
copy step is pure overhead. Rejected in favour of the clean recreate.

### Option D — Scale to 6 light + 0 heavy and run heavy jobs as
elevated light jobs

Avoids the heavy-class operational complexity (Docker-in-LXD, longer
first-deploy, larger blast radius from `security.nesting=true`).
Rejected because the workloads that need `services:` containers or
nested `docker build` cannot run at all on a non-nesting runner —
this isn't a performance tradeoff, it's a feature gate.

## References

- ADR-0002 — Ephemeral runners by default (no state to preserve on
  rename, hence the recreate-over-rename choice).
- ADR-0006 — Two runner classes: light and heavy (where the workload
  distribution justifying 4+2 lives).
- ADR-0010 — Substrate vs workload layering (profiles own caps; this
  ADR owns the names that consume them).
- ADR-0012 — Ephemeral runners via systemd-only supervision (the loop
  that depends only on the runner name and auth-helper URL).
- `ansible/inventory/production/group_vars/lxd_hosts/runners.yml` —
  the fleet declaration.
- `scripts/nuke-runner.sh` — the migration tool.
