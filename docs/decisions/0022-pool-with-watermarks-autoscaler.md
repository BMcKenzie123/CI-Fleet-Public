# 0022 — Pool-with-watermarks autoscaler with asymmetric cooldown

- **Status:** accepted
- **Date:** 2026-04-29

## Context

Phases 1–7 deployed a static fleet of 4 ci-light + 2 ci-heavy
runners. The light pool tends to either sit ~80 % idle (PR review
hours) or stack a queue 6+ deep (CI bursts before a release). The
existing static sizing optimises for the average and pays for it
twice: idle capacity in slow hours, queued jobs in busy ones.

Phase 8b introduces dynamic capacity for the *light* class only
(heavy stays static — see ADR-0024). The choice is what shape that
dynamism takes. Three patterns were on the table:

1. **Per-job ephemeral runners.** Spin one LXC per queued job; tear
   it down when the job finishes. Simplest model conceptually but
   each runner takes ~30 s to register against GitHub, and a CI
   burst would queue all jobs behind that registration latency.
2. **Predictive autoscaler.** Look at workflow-run-volume history
   and pre-warm a runner pool 10 min ahead of the next expected
   spike. Real ML / heuristic surface; large operational footprint.
   Useful for fleets where registration is expensive (cloud VMs);
   our LXC boot + register is ~20 s.
3. **Pool-with-watermarks.** Maintain a pool whose size grows when
   idle capacity falls below a low-water mark and shrinks when idle
   capacity exceeds a high-water mark. Standard Kubernetes-style
   autoscaler shape; maps naturally onto the existing static
   inventory model (`tenants.ci.runners`) by reserving a static
   range for inventory-declared runners and a dynamic range for the
   autoscaler.

The trade-off across the three is *latency vs accuracy*. Pattern 1
gives the fewest idle runners but worst job-start latency; pattern 2
gives best burst absorption but is a separate engineering problem;
pattern 3 lands in the middle with the smallest operational
footprint.

A second decision is the cooldown model. Symmetric cooldowns
(scale_up_for == scale_down_for) flap under any oscillation just
above / just below the watermark. Asymmetric values
(scale_up_for << scale_down_for) match the cost asymmetry: a
delayed scale-up costs queued jobs (visible, painful), a delayed
scale-down costs ~£0 of idle CPU time on existing capacity (cheap).
Industry default is roughly 60 s up / 5–10 min down.

## Decision

Use the pool-with-watermarks model with asymmetric cooldown:

- `scale_up`: when `idle_runners < scale_up_idle_threshold` for
  `scale_up_for` (default 60 s), and `total < max_light` (default 8).
- `scale_down`: when `idle_runners > scale_down_idle_threshold`
  (default 3) for `scale_down_for` (default 600 s), and
  `total > min_light` (default 2), and a *dynamic-range* idle
  runner exists.
- `scale_for` values are inventory-tunable; defaults pinned to 60 s
  / 600 s.
- One runner at a time (single-runner-create / single-runner-
  delete). Predictable; trivially testable; matches the
  github_runner role's per-runner shape.

Static range (`runner-light-01..04`) is protected by the role; the
autoscaler is forbidden from destroying inventory-declared runners
even if the high-watermark fires. Dynamic range
(`runner-light-05..99`) is owned by the autoscaler.

## Consequences

### Positive

- Idle hours run at `min_light` (2), saving ~50 % of light fleet
  capacity vs. the previous static 4.
- Burst hours grow up to `max_light` (8) automatically; the operator
  no longer pages on "fleet is at capacity".
- Asymmetric cooldown damps flapping: the 60 s / 600 s split makes a
  scale-up-then-scale-down round trip take 11 minutes minimum.
- Single-runner-at-a-time keeps the scale logic simple. A burst that
  would saturate 3+ new runners drains over 3+ minutes; "best-
  effort burst absorption" is a documented behaviour, not a bug.

### Negative

- Up to ~60 s queue latency on the first burst job that arrives
  after a scale-up window starts. Subsequent jobs in the same burst
  wait at most one runner-spin (~30 s) per additional runner.
- Cooldown choice is a hyperparameter: bad values produce flap or
  sluggishness. We accept tuning after a week of operation.
- Heavy runners are excluded — see ADR-0024.

### Neutral

- The autoscaler's metrics (`ci_fleet_autoscaler_*`) become a
  permanent surface in the observability handoff. The integration
  team's dashboard set grows by one panel group.

## Alternatives considered

### Per-job ephemeral

Each queued job spawns its own runner; runner exits after one job.
The actions-runner agent already supports this via `--ephemeral`
(we use it for re-registration, not for spawning). Operationally,
it makes "scale" a function of job arrival rate, which sounds
elegant but means every job pays the runner-register latency
end-to-end.

### Predictive

Forecasting workflow-run volume from history is an ML / heuristic
problem with its own infrastructure. Not warranted at this fleet
size; pattern 3 covers the burst case cheaply.

### Symmetric cooldown

Set scale_up_for == scale_down_for. Either both small (flaps under
oscillation) or both large (responds slowly in both directions).
Both worse than the asymmetric variant for our cost asymmetry.

## References

- ADR-0023 — Signal source for autoscaler decisions.
- ADR-0024 — Heavy runners stay static.
- ADR-0025 — Autoscaler runs on host (not LXC).
- ADR-0026 — Drain semantics deferred to Phase 8.x.
- `autoscaler/autoscaler/decisions.py` — implementation.
