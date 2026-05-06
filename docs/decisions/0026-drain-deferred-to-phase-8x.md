# 0026 — Drain semantics deferred to Phase 8.x

- **Status:** accepted
- **Date:** 2026-04-29

## Context

When the autoscaler decides to scale down `runner-light-NN`, the
clean operation is:

1. Mark the runner as "draining" — the GitHub Actions API
   advertises it as offline so no new jobs are dispatched to it.
2. Wait for the currently-running job (if any) to finish.
3. De-register the runner.
4. Destroy the LXC.

This sequence is what GitHub Actions documents as the
graceful-removal flow. Without it, scaling down a runner mid-job
kills the job partway through; the workflow run reports the job
as failed (the runner went away), the operator sees a CI failure
that has nothing to do with the code under test, and the burst
that triggered the scale-up gets re-queued.

In Phase 8b's pool-with-watermarks model the *probability* of the
race is small:

- Scale-down only fires when `idle_count > 3` for 600 s. The
  victim selection only picks runners whose latest snapshot says
  idle (`online && !busy`).
- The exporter polls every 30 s. The autoscaler polls every 15 s.
  A race window opens when a job arrives at runner-light-N
  *between* the snapshot that flagged it idle and the
  ansible-playbook call that destroys its LXC.
- That window is bounded by the polling cadence (≤ 45 s) plus
  the time it takes the autoscaler's task queue to dispatch the
  delete (sub-second). With the exporter cache that's ~30-45 s.

The simplest mitigation is to round-trip the scale-down through
GitHub's `/orgs/{org}/actions/runners/{id}` `busy` field one more
time before the delete fires; if the runner has flipped busy in
the last poll, the autoscaler aborts the scale-down with a metric
label. That's a handful of lines of code but adds a second auth
chain (registration tokens vs the runner ID lookup the exporter
already does) and a second source of "is this runner busy" truth.

Drain semantics — the proper graceful-removal flow — are a
larger surface:

- The actions-runner agent supports `--ephemeral` (we use it) but
  there is no first-class "drain" mode that survives the runner's
  next-job restart cycle. Implementing drain means either
  short-circuiting the systemd unit's restart, or de-registering
  via the API and waiting on `busy → false` (a poll loop).
- The de-register path is racy in the other direction: a runner
  in the middle of `./run.sh listen` won't notice that its
  registration was removed until its next job assignment, by
  which point the assignment fails.

For Phase 8b's first ship, the team decided to accept the race and
revisit drain when we have operational data on how often it
actually fires.

## Decision

Phase 8b ships without drain semantics. The autoscaler's
scale-down picks an idle runner and destroys it; if a job arrived
in the window between snapshot and destroy, that job fails.

The mitigation surface is constrained:

- `scale_down_for=600` keeps the high-watermark slow, so victims
  are nearly always genuinely idle.
- `pick_scale_down_victim` only considers runners whose *latest*
  snapshot says idle.
- `nuke-runner.sh` exits with rc=4 if `lxc delete` fails (e.g.
  because the runner is currently mid-job and held a lock); the
  autoscaler labels the metric `result="error"` and the operator
  sees `CiFleetAutoscalerErrorRate` if it persists.

Phase 8.x can layer drain on top:

- Add a "drain" intermediate state to the autoscaler's state
  file.
- Issue an `actions/runners/{id}/disable` (when the API supports it)
  or a sentinel-file in the runner's host-state dir that
  lifecycle.sh checks before re-registering.
- Convert the synchronous delete into an async wait-for-busy=false
  loop.

When that lands, ADR-0026 supersedes itself; this ADR documents the
intentional trade-off in the meantime.

## Consequences

### Positive

- Phase 8b's scale-down logic is one ansible-playbook + one bash
  script. Easy to reason about, easy to verify.
- The race window's expected impact is small at current fleet size.

### Negative

- A scaled-down job *will* fail if the race fires. The integration
  team will see CI runs marked failed where the actual code was
  fine; they re-queue.
- The error mode is recognisable in the metrics
  (`runner_deletions_total{result="error"}`) but not in the
  user-facing CI dashboard.

### Neutral

- The Phase 8b verification workflow (`autoscaler-verify.yml`)
  exercises scale-down only after a 700 s idle window, which is
  long enough that the race shouldn't fire in practice.

## Alternatives considered

### Pre-delete busy re-check

Add one more API call before scale-down: re-fetch the runner's
busy state via the GitHub API directly, abort if it flipped. Cheap
implementation; doesn't fix the fundamental race (the runner could
still flip busy in the milliseconds between re-check and delete)
but shrinks the window. Considered for Phase 8b and dropped: the
current snapshot freshness (≤ 30 s) is good enough for first ship.

### Full drain semantics

Implement the proper graceful-removal flow described above.
Roughly doubles the autoscaler's state shape and adds a second
async surface. Out of scope for Phase 8b; tracked as Phase 8.x.

## References

- ADR-0012 — Ephemeral runners via systemd.
- ADR-0022 — Pool-with-watermarks autoscaler.
- `autoscaler/autoscaler/decisions.py::pick_scale_down_victim`.
- `scripts/nuke-runner.sh` exit codes.
