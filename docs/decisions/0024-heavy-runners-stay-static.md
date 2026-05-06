# 0024 — Heavy runners stay static

- **Status:** accepted
- **Date:** 2026-04-29

## Context

Phase 8b adds dynamic capacity for the light runner class. The
question is whether the same model applies to ci-heavy.

The two classes have very different cold-start economics
(see ADR-0006 for the original light/heavy split):

- **ci-light**: 2 vCPU / 4 GB / no nesting. LXC boot ~5 s. Runner
  binary install (extract pinned tarball) ~10 s. First job runs
  ~30 s after the autoscaler fires.
- **ci-heavy**: 4 vCPU / 8 GB / nesting on. LXC boot ~5 s. Runner
  binary install ~10 s. **Plus** a Docker install inside the LXC:
  apt update + ~250 MB of docker-ce + containerd. First-deploy
  cost on a heavy runner is multi-minute (RUNBOOK "Heavy runner
  first-deploy latency"). Subsequent re-applies short-circuit on
  the dpkg gate, but the autoscaler's "create" *is* a first-deploy
  every time.

Heavy runners also have richer state. Light runners are
stateless ephemerals — every job starts on a fresh LXC. Heavy
runners need Docker to come up cleanly per spawn; mid-burst
Docker bring-up errors are harder to diagnose than missing
capacity.

Demand pattern matters too. The team's current heavy-runner
utilisation is ~10 % (mostly nightly Docker-based integration
tests). The marginal value of an autoscaled heavy fleet is small;
the marginal complexity is large.

## Decision

The autoscaler operates on the *light* class only. Heavy runners
remain inventory-declared in `tenants.ci.runners` (default 2 ×
ci-heavy) and are excluded from the autoscaler's scope by name and
by class.

Specifically:
- The autoscaler reads only `ci_fleet_runner_*{runner_class="light"}`
  from the exporter (the parser drops other classes).
- The autoscaler's runner-name regex (`^runner-light-\d{2,3}$`)
  refuses to act on `runner-heavy-*` names.
- The single-runner playbook (`autoscaler-create-runner.yml`)
  asserts `runner_profile == 'ci-light'`.

If heavy demand grows enough to warrant autoscaling, Phase 8.x or
Phase 9 picks it up — by extending the watermark model to a
per-class shape, not by widening the existing scope.

## Consequences

### Positive

- Phase 8b ships small. One runner class, one set of watermarks,
  one set of metric labels.
- No need to model Docker-install failure modes inside the
  autoscaler; the heavy runners that do exist are deployed once and
  stay up.

### Negative

- Heavy-runner queue depth is still a manual-intervention case.
  The integration team's existing alert on
  `ci_fleet_runner_busy{runner_class="heavy"} == count(ci_fleet_runner_online{runner_class="heavy"})`
  fires; the operator adds a heavy runner via inventory edit.

### Neutral

- The heavy class can be opted into autoscaling later without
  breaking the inventory shape — a `tenants.ci.autoscaler.heavy`
  block parallel to the light one would extend cleanly.

## Alternatives considered

### Autoscale heavy with the same watermark logic

Re-use the same loop, parameterise on class. Cheapest commit-wise.
Rejected because the cold-start cost difference makes the same
`scale_up_for=60s` either too slow (heavy runner not ready by the
time the cooldown elapses) or too eager (multiple scale events
queue while the first is still installing Docker).

### Autoscale heavy with a different watermark profile

Same logic, different `scale_up_for` (e.g. 5 min). Doable but
adds a second axis to the inventory shape and a second test
matrix to the verification workflow. Not justified by current
demand.

### Pre-warm heavy capacity before nightly jobs

Cron-driven scale-up at 22:00 UTC. Solves the actual hot path
(nightly Docker tests) without engaging the autoscaler at all.
Considered for Phase 8.x as a separate improvement.

## References

- ADR-0006 — Runner classes light vs heavy.
- ADR-0013 — Runner naming and class conventions.
- ADR-0022 — Pool-with-watermarks autoscaler.
- RUNBOOK "Heavy runner first-deploy latency".
