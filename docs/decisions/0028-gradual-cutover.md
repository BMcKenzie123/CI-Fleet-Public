# 0028 — Gradual per-workflow cutover for Phase 9 migration

- **Status:** accepted
- **Date:** 2026-04-30

## Context

Phase 9 migrates consumer workflows across `bmckenziedev` repos
from `runs-on: ubuntu-latest` to the ci-fleet self-hosted runners.
The migration touches workflows the team uses every day; a
regression on a critical workflow can stall PRs for the whole org
until rolled back.

The choices we have to make are:

1. **PR scope.** One PR that flips an entire repo? One PR per
   workflow? One PR per `runs-on:` block?
2. **Confidence threshold.** When does a migrated workflow count as
   "done"? Single green run? Some number of green runs?
3. **Repo order.** Which repo migrates first? Some repos have more
   blast radius than others.
4. **Self-migration.** ci-fleet's own CI runs on workflows in
   `.github/workflows/` of this repo. Migrating those onto the
   substrate they manage is conceptually circular and operationally
   risky.

We have observability per-runner (Phase 7's exporter) and queue
visibility per class. What we do not have yet is a per-workflow
migration tracker; that's Phase 9.0b. This ADR locks the *process*
so the tracker has well-defined columns to populate.

The guiding philosophy is borrowed from how every other risky
infra change in this repo lands: the smallest reversible step,
verified, then the next.

## Decision

### Per-workflow PR scope

One PR per workflow file. Branch name:
`feat/phase-9-migrate-<repo>-<workflow>`.

The PR's diff is small by construction: change `runs-on:` from
`ubuntu-latest` to `[self-hosted, linux, light]` (or `heavy`) for
each job, plus a one-line comment recording the rollback target.

Workflows with a `strategy.matrix` whose entries differ in
`runs-on` are still one PR — `runs-on:` per matrix entry is part
of the same workflow file.

Workflows that genuinely need to stay on `ubuntu-latest` (macOS,
Windows, jobs that hit `localhost` services on the GitHub-hosted
runner image) are not migrated; they get an explanatory comment in
the workflow but no `runs-on` change. ADR-0029 spells out the
fallback path requirement.

### Three-consecutive-green-runs threshold

A migrated workflow is mergeable when its `runs-on` change has
produced **three consecutive successful runs** on the migration
branch. The runs may be triggered by:

- regular `push` events to the branch as part of iteration,
- manual `workflow_dispatch` invocations after the branch settles,
- `pull_request` events from the migration PR itself.

What counts as a "run" is the workflow run's overall conclusion.
Re-runs of failed jobs reset the counter; a workflow that was
rerun-to-green after a failure does not count toward the three.

Failure modes that block merge:
- New flakiness that didn't exist on the GitHub-hosted baseline.
- Wall-clock duration regressions > 50 % (under investigation
  before merge — slowness is a signal, not necessarily a blocker).
- Any job that fails on self-hosted but passes on the same code on
  `ubuntu-latest` re-run.

If failures are environmental (e.g. transient turbo-cache miss
storms) and reproducible from the repo, fix the environment first
and reset the counter.

### Per-repo cutover order

Migration order is **lowest blast radius first**:

1. **`ci-fleet`** — self-test the substrate (see exception below).
2. **`tradeup.tf`** — Next.js + Python; lower stakes; small team
   surface.
3. **`checkpaint.tf`** — TimescaleDB-heavy; needs heavy-class
   exercise.
4. **`bedrock.tf`** — highest stakes; goes last so the playbook is
   well-rehearsed by the time it touches it.
5. **`autobot-fork-of-fork`** — only when it exists; depends on
   the bot software deploy landing first.
6. **`trading-analysis`** — deprecated; explicitly skipped.

Within a repo, the order is "shortest, simplest workflow first"
(usually `lint.yml`), then progressively longer / more
integration-heavy ones.

### ci-fleet self-migration

ci-fleet's CI runs on this repo's own workflows. Migrating those
to the fleet they manage means: if the substrate breaks, the CI
that would test the fix can't run. The cure for a broken substrate
becomes part of the broken substrate.

Phase 9 still migrates ci-fleet first, but with a **bootstrap
exception**: at least one workflow — currently `lint.yml`, which
runs `pre-commit` and is fast enough that GitHub-hosted minutes
aren't a concern — stays on `ubuntu-latest` permanently. Other
ci-fleet workflows (molecule tests, ADR check, secret-scan) move
to `[self-hosted, linux, light]`. ADR-0029 makes the bootstrap
exception explicit and documents which workflow holds it.

The reasoning for "first anyway, with an exception" rather than
"last":

- Self-migration finds substrate bugs that consumer workflows
  would also hit. Better to find them on the fleet's own repo
  where the maintainer is the same as the migrator.
- The fleet has been verified end-to-end across Phases 1-8; the
  remaining migration risk is overwhelmingly about workflow shape
  (caches, secrets, sudo expectations), not substrate failure.
- The bootstrap exception means a substrate failure still has a
  way to deploy a fix.

## Consequences

### Positive

- **Each PR is small and reversible.** A single-workflow regression
  reverts in one line; the rest of the migration continues
  unaffected.
- **Repo order spreads risk.** By the time `bedrock.tf` moves, the
  same change has been made and rolled out four times on lower-
  stakes repos.
- **Three-runs threshold catches first-job flakiness.** Self-hosted
  has different cold-cache behaviour than `ubuntu-latest`; the
  first run on a fresh runner often differs from steady-state.
  Insisting on three runs forces at least one steady-state run.

### Negative

- **More PRs, more review time.** A repo with 12 workflows is 12
  PRs instead of 1. Mitigated by the diffs being trivial to review
  (one-line `runs-on:` change + a comment).
- **Migration window is longer.** A big-bang would finish in days;
  this approach is weeks. Accepted as the cost of low blast
  radius.
- **The three-runs threshold is fuzzy at low workflow frequency.**
  A workflow that only runs nightly takes ≥ 3 nights to clear the
  bar. Mitigated by `workflow_dispatch` invocations.

### Neutral

- The migration tracker (Phase 9.0b) operationalises this: each
  row records the workflow's status (planned → in-progress →
  migrated → blocked) and the consecutive-green count.

## Alternatives considered

### Option A — One PR per repo

Flip every workflow in a repo at once. Faster to write, much
smaller review surface in aggregate. Rejected because a single
broken workflow blocks the whole PR; the PR ends up reverted in
full; we lose all the workflows that were fine.

### Option B — Big-bang org-wide

One coordinated cutover day for everything. Cheapest in elapsed
time, most expensive in blast radius. Rejected — the whole reason
this fleet exists is that we already lived through what happens
when CI suddenly stops working for everyone.

### Option C — One green run is enough

Faster cycle. Rejected because the first run on a freshly migrated
workflow often hits a cold-cache path, a missing env var, or a
sudo / network surprise that the second run hides. The third run
catches actual flakiness.

### Option D — Migrate ci-fleet last

Lowest immediate risk to the substrate's own deploys. Rejected:
self-migration finds bugs everyone else would hit, and going first
means the fleet's maintainer is the one debugging them — fastest
feedback loop. The bootstrap exception (ADR-0029) handles the
"can't deploy a fix" failure mode without deferring the migration.

### Option E — Per-job rather than per-workflow PRs

Change one job's `runs-on:` per PR. Strictly smaller. Rejected:
matrix builds and reusable workflows make per-job PRs awkward, and
the reviewer cost (3-5 PRs per workflow) outweighs the marginal
risk reduction over a per-workflow PR.

## References

- ADR-0027 — Runner label scheme (the contract each migration PR
  conforms to).
- ADR-0029 — Fallback path requirement (rollback procedure each
  migrated workflow must support).
- `docs/operations/CI_MIGRATION_GUIDE.md` — the consumer-facing
  procedure for running this process.
- `RUNBOOK.md` "CI Migration" — operator-side support for
  in-flight migrations.
