# 0029 — Every migrated workflow must document its fallback path

- **Status:** accepted
- **Date:** 2026-04-30

## Context

ADR-0028 commits Phase 9 to a per-workflow gradual cutover. Each
migrated workflow swaps `runs-on: ubuntu-latest` for
`runs-on: [self-hosted, linux, light|heavy]`. After merge, the
workflow runs on the fleet by default.

Two failure scenarios are inevitable:

1. **Substrate outage.** Autoscaler stuck, auth-helper down,
   nftables misconfiguration after a substrate change, host
   reboot. While the operator works the RUNBOOK, every migrated
   workflow either queues forever or fails immediately. Reverting
   to `ubuntu-latest` for the affected workflows is sometimes the
   right answer — sometimes it isn't (a 10-minute outage probably
   isn't worth the churn). The decision needs to be cheap when it
   is the right answer.
2. **Per-workflow regression.** A migrated workflow worked at
   merge but starts failing later — a new dependency that
   GitHub-hosted's image had pre-installed, a flaky test that
   only manifests on the fleet's slightly different network
   shape. Reverting *that one workflow* is the typical fix while
   the underlying issue is investigated.

Without a documented rollback target, every revert becomes a
mini-research project: which workflows used to work? What did the
`runs-on:` line used to say? Should I revert everything in the
repo or just this one? The cost of "operator hesitates for 30
seconds" times "every migrated workflow times every outage" adds
up.

The ci-fleet repo has its own special case (ADR-0028): some of
its workflows are the workflows that test fixes to ci-fleet. If
those are 100 % on the fleet, a substrate outage breaks the path
to deploying its own fix.

## Decision

### Every migrated workflow declares its rollback target

Every workflow migrated under Phase 9 carries a one-line comment
immediately above the `runs-on:` line, naming what it would
revert to:

```yaml
# fallback: ubuntu-latest          (Phase 9 — migrated 2026-05-NN)
runs-on: [self-hosted, linux, light]
```

The comment is mandatory in the migration PR (`grep`-able by the
ADR check) and is preserved through subsequent edits.

The fallback target is almost always `ubuntu-latest`. If a
workflow is migrating from `ubuntu-22.04` or another pinned
runner image, that's what it falls back to.

For `runs-on:` blocks inside `strategy.matrix`, the same comment
appears on the matrix entry; one comment per `runs-on:` literal.

### Rollback procedure

A rollback is a one-line edit in a one-line PR:

```diff
- # fallback: ubuntu-latest          (Phase 9 — migrated 2026-05-NN)
- runs-on: [self-hosted, linux, light]
+ # fallback: ubuntu-latest          (rolled back YYYY-MM-DD: <reason>)
+ runs-on: ubuntu-latest
```

The PR title is `chore(ci): roll back <repo>/<workflow> to
ubuntu-latest`. The PR body links to the issue tracking the
underlying cause. Merge after one green run.

This is intentionally not a `git revert` of the migration commit
— a revert would lose the comment, and the comment is the
artifact that lets a future maintainer find out the workflow was
ever migrated.

When the underlying issue is fixed, re-migration is a normal
Phase 9 PR (ADR-0028's three-greens threshold applies again).

### ci-fleet's bootstrap workflow stays on `ubuntu-latest` forever

ci-fleet's `lint.yml` (or whichever workflow is currently the
fastest, lowest-dependency check; today it is `lint.yml` running
`pre-commit`) is a permanent exception:

```yaml
# fallback: self (this workflow is the bootstrap; do not migrate)
runs-on: ubuntu-latest
```

Rationale: if the substrate breaks, `ansible-lint` /
`shellcheck` / `gitleaks` running on a GitHub-hosted runner is
the verification gate that lets a substrate fix merge. Every
other ci-fleet workflow can be on the fleet (and will be); this
one cannot. The comment marker (`fallback: self`) is what
prevents a future migrator from "finishing the job".

The bootstrap workflow's role is documented in
`CI_MIGRATION_GUIDE.md` so the next person to look at ci-fleet's
workflows understands why one of them is different.

### Substrate-outage rollback is operator-driven

When the autoscaler is down for > 30 minutes (per the alert
`CiFleetAutoscalerStuck`, defined in
`docs/observability/RECOMMENDED_ALERTS.yml`) the on-call has
permission to:

1. Open a single PR rolling back the most-affected workflows
   (typically: anything that runs on every push to `main`) to
   their fallback targets.
2. Merge it without waiting for review (the rollback diff is
   trivially safe; the comment trail records what was rolled
   back).
3. Re-migrate via normal Phase 9 PRs after the substrate is
   restored.

The 30-minute threshold is chosen so transient blips
(< 30 min — autoscaler restart, momentary auth-helper outage)
don't trigger churn, but a real outage does.

## Consequences

### Positive

- **Rollback is a one-line PR every time.** No archaeology, no
  ambiguity about what to revert to.
- **Comment trail makes migrated workflows discoverable.**
  `git grep "^# fallback:"` lists every workflow under the Phase
  9 contract.
- **ci-fleet retains a bootstrap path.** A substrate failure does
  not strand the fix.
- **Operators have explicit license to roll back during outages.**
  No PR-review-during-incident anti-pattern.

### Negative

- **Comment churn.** Every `runs-on:` block carries an extra
  line. Mitigated by the line being load-bearing — it is
  documentation that operators rely on.
- **Bootstrap exception is a permanent edge case.** Future
  ci-fleet maintainers will see one workflow that is not
  migrated and might be tempted to "fix" it. Mitigated by the
  `fallback: self` marker and the explicit treatment in the
  guide.
- **Rollback PRs need a reason in the comment.** Adds a tiny
  amount of friction when the cause is obvious (substrate
  outage). Accepted — the comment trail's value is the audit, not
  the prose.

### Neutral

- The fallback declaration does not change runtime behaviour.
  GitHub Actions ignores comments. The contract is enforced by
  reviewers and (eventually) by lint.

## Alternatives considered

### Option A — Use a workflow-level env or var to flip targets

Define `runs-on: ${{ vars.CI_FLEET_RUNS_ON || 'ubuntu-latest' }}`
and flip the org variable to roll everything back at once. Tempting
because it makes substrate-outage rollback a one-click operation.
Rejected on two grounds:
- It hides the routing decision from each workflow file. A
  reader of the workflow can no longer tell where it runs without
  also looking up the org variable.
- It's all-or-nothing: a per-workflow regression can't be rolled
  back in isolation without un-flipping the variable for everyone.

The per-workflow comment + per-workflow PR approach is more
verbose but more precise.

### Option B — Auto-fallback via job retry on `ubuntu-latest`

`continue-on-error: true` plus a second job that runs only if the
self-hosted job failed. Doable, but doubles compute on every
failure (we get billed for both attempts), and changes the
workflow's success semantics in subtle ways (downstream jobs see
the second attempt's outcome, not the first). Rejected.

### Option C — No documented fallback; trust git history

The migration commit has the old `runs-on:` value in its diff;
git revert restores it. Works, but doesn't survive subsequent
edits to the same workflow (the migration commit may not be the
latest touch), and gives the operator no breadcrumb without a
log dive. Rejected — the comment is cheap insurance.

### Option D — Migrate ci-fleet's bootstrap workflow too, accept
the circular dependency

Rejected. The whole point of the bootstrap exception is that it
costs nothing (a few minutes of GitHub-hosted time per push) and
buys a guaranteed deploy path for substrate fixes. The circular
dependency is a real failure mode, not a hypothetical one.

## References

- ADR-0027 — Runner label scheme (defines what each migrated
  workflow's `runs-on:` looks like).
- ADR-0028 — Gradual per-workflow cutover (the migration process
  this fallback supports).
- `docs/operations/CI_MIGRATION_GUIDE.md` "Rollback procedure".
- `RUNBOOK.md` "CI Migration" section.
- `docs/observability/RECOMMENDED_ALERTS.yml` —
  `CiFleetAutoscalerStuck` thresholds.
