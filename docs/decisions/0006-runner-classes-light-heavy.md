# 0006 — Two runner classes: light and heavy

- **Status:** accepted
- **Date:** 2026-04-27

## Context

Host budget on `app-1`: i9-9900K (8C/16T), 128 GB RAM. The
GitHub-hosted runner that we ran out of minutes on was 2 vCPU / 7 GB
— our jobs already fit a small slot, but the queue depth is what
killed us. We need to replicate the small-slot economics while having
a few bigger slots for the workloads that actually need them.

Looking at the existing CI workload distribution (from the GitHub
Actions usage we just exhausted):

- **Lint, type-check, unit tests, small builds:** seconds to minutes,
  little RAM, no Docker. The vast majority of jobs.
- **Integration tests, full builds, jobs that use `services:` or run
  `docker build`:** minutes to tens of minutes, real RAM, need nested
  Docker support. A small fraction of jobs but they're the long ones.

Running everything on one big runner class wastes capacity (a `npm
run lint` job pinning 4 vCPU and 8 GB blocks two real workloads from
running concurrently — and we just demonstrated we don't have
capacity to spare). Running everything on a small class breaks heavy
jobs.

## Decision

Define two LXD profiles and label runners accordingly:

| Class      | vCPU | RAM   | Disk  | `security.nesting` | Labels                                    |
|------------|------|-------|-------|--------------------|-------------------------------------------|
| `ci-light` | 2    | 4 GB  | 20 GB | false              | `self-hosted, linux, app1, light`         |
| `ci-heavy` | 4    | 8 GB  | 40 GB | true               | `self-hosted, linux, app1, heavy, docker` |

Default fleet: 4× light + 2× heavy → 16 vCPU committed (overcommitted by
design), 32 GB RAM committed.

Workflows opt in:

```yaml
runs-on: [self-hosted, app1, light]   # default for most jobs
runs-on: [self-hosted, app1, heavy]   # integration / Docker-needing jobs
```

## Consequences

### Positive

- Scheduler does the right thing: light jobs go to light runners, heavy
  jobs go to heavy runners. No head-of-line blocking from a small job
  hogging a large slot.
- Capacity is spent where it matters. Most jobs are light; we have many
  light slots.
- Two classes is the smallest set that meaningfully covers the workload.
  Easy to remember. Easy to label.

### Negative

- Workflow authors must know about the labels. Mitigated by an org-wide
  workflow template and a brief note in CONTRIBUTING-style docs in the
  workflows themselves.
- `ci-heavy` enables `security.nesting`, which widens the kernel attack
  surface (SECURITY.md T7). Accepted because nested Docker is a hard
  requirement for the workloads in question, and the class is reserved
  for trusted internal jobs by org-runner-group access controls.
- Two profiles to maintain instead of one.

### Neutral

- If the workload distribution shifts, the count knobs (`ci_runners.light`,
  `ci_runners.heavy`) make rebalancing a one-line change.

## Alternatives considered

### Option A — One class

Simpler, but either small (breaks heavy jobs) or large (wasteful). No
matter which way you size it, you're wrong half the time.

### Option B — Three classes (small, medium, large)

Diminishing returns. Three labels to remember, three pools to size, only
slightly better resource fit. Not worth the cognitive overhead at this
scale.

### Option C — Per-job dynamic sizing

Set CPU/RAM at job dispatch time, not at runner creation time. Possible
with autoscaling (workflow_job webhook → on-demand container creation).
Adds a control plane. Defer until queue depth tells us we need it.

## References

- ADR-0001 (LXD over Docker — nesting comes from the LXD profile).
- ADR-0002 (ephemeral — class is set at registration time).
