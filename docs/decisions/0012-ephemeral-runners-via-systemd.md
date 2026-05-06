# 0012 — Ephemeral runners via systemd-only supervision

- **Status:** accepted
- **Date:** 2026-04-27

## Context

ADR-0002 settled that every runner is `--ephemeral`: register, run one
job, exit, re-register. Phase 3 has to choose *how* the "exit, then
restart with a fresh registration" loop is supervised. Three patterns
are in the ecosystem:

1. **systemd `Restart=always` inside the runner LXC.** The actions-runner
   binary runs as a systemd unit; on exit, systemd restarts it; a wrapper
   script (called by `ExecStart`) fetches a fresh registration token from
   auth-helper and re-registers before re-execing `./run.sh`. One LXC,
   one unit, one runner.

2. **actions-runner-controller (ARC) on Kubernetes.** GitHub-blessed.
   ARC watches `workflow_job` webhooks, scales a `RunnerSet` up by
   spawning fresh pods per job, and tears them down after. Genuinely
   elastic — runners only exist while jobs need them.

3. **Docker spawn-per-job from a long-lived host agent.** A persistent
   "dispatcher" process listens for jobs, spawns a fresh Docker container
   per job (with the runner binary baked in or mounted), and reaps it on
   completion. Same elasticity as ARC, no Kubernetes.

The ci-fleet substrate is LXD on a single bare-metal host (ADR-0001),
operated by one person (ADR-0008). There is no Kubernetes control
plane to lean on, and the constraint "operable by one person who
already runs Ansible against this host" rules out adopting one for
this single use case.

## Decision

Phase 3 supervises ephemeral runners with **systemd `Restart=always`
inside each runner LXC**. One LXC per runner; one
`github-runner.service` unit per LXC; the unit's `ExecStart` is a
small `lifecycle.sh` script that:

1. Calls auth-helper for a fresh registration token.
2. Removes any stale registration left over from a previous start.
3. Calls auth-helper again for a registration-time token (the first
   was consumed by the remove).
4. Runs `./config.sh --ephemeral --replace --unattended …`.
5. `exec`s `./run.sh`.

When `./run.sh` exits (success or failure), the unit's exit triggers
`Restart=always`, the script runs again, the loop continues. There is
no separate dispatcher process; systemd's restart machinery is the
"control plane."

## Consequences

### Positive

- **No new control plane.** Operators already know systemd; the unit
  file is 20 lines; failures show up in `journalctl -u github-runner`
  exactly where the runbook says to look. Onboarding cost: zero.
- **Tight failure semantics.** If auth-helper is down, the lifecycle
  script fails, systemd retries every `RestartSec=5s`. The fleet
  drains gracefully without spinning. If GitHub is down, the same.
  No state machine to debug; just `journalctl`.
- **No Kubernetes runtime.** A K3s/k0s deployment for one fleet of
  ephemeral runners is a fully separate operational surface — its
  own upgrade cadence, its own RBAC, its own etcd. ADR-0001 already
  rejected that for the substrate; this ADR reaffirms it for the
  workload.
- **Lifecycle is auditable.** The script is in the repo; the systemd
  unit is in the repo; what runs on the host is what's in the repo.
  No webhook handlers, no operators reconciling state, no controller
  pods.
- **Cheap to scale.** Phase 4 adds runners by extending the `runners`
  list in `runners.yml` — same role, same script, same unit. No
  fleet-level coordinator to deploy.

### Negative

- **Not elastic.** A runner LXC sits idle between jobs, holding its
  share of the resource caps. With one runner and a small fleet
  (Phase 3-4) this is fine; at fleet sizes where idle waste matters
  we'd revisit. ARC's scale-on-job-arrival is theoretically nicer.
- **Cold-start every job.** Each job pays the registration cost (~3-5s:
  fetch token, `./config.sh`, listener handshake). Acceptable on
  a CI tier where tests routinely run for minutes.
- **Per-runner LXC = a few hundred MB of RAM at idle.** ARC pods
  start at zero. We are nowhere near memory-bound on app-1 (128 GB),
  so this is paid willingly.

### Neutral

- **No `ExecStopPost` cleanup.** Because each LXC hosts one runner
  and the runner re-uses the same writable layer across restarts,
  we deliberately don't wipe `_work/` between cycles inside a single
  LXC. ADR-0002's "no state survives" guarantee is preserved by the
  fact that GitHub deregisters ephemeral runners between jobs and
  `--replace` ensures registration starts fresh — but workspace
  files DO carry over within an LXC's lifetime. Operators who want
  per-job filesystem isolation should destroy + recreate the LXC,
  which is exactly what `nuke-runner.sh` does.

## Alternatives considered

### Option A — actions-runner-controller (ARC) on Kubernetes

GitHub's recommended path for self-hosted scale. Per-job pods, webhook-
driven, autoscaling, well-documented. Rejected because it requires a
Kubernetes runtime we'd have to deploy and maintain solely for this
workload. ADR-0001 already established LXD as the runtime; introducing
K8s alongside it doubles the operational surface for one operator with
a one-host fleet. Revisit if/when the fleet outgrows a single host or
the team grows past one operator.

### Option B — Docker spawn-per-job from a host-side dispatcher

Pattern used by `myoung34/docker-github-actions-runner` and similar.
A long-lived "dispatcher" process subscribes to `workflow_job` webhooks
or polls the runners API, then spawns a fresh container per job and
reaps it. Simpler than ARC, more elastic than systemd-only, but the
dispatcher itself is now the new control plane — its outages take the
fleet down silently, its bugs become *our* bugs to maintain. Rejected
for the same "fewer moving parts" reason as ARC. systemd is already
running; it's the cheapest possible scheduler.

### Option C — Persistent runners with manual workspace cleanup

Already rejected by ADR-0002 on threat-model grounds (T4 — persistent
backdoor). Not reconsidered here.

## References

- ADR-0001 — LXD over Docker (substrate runtime choice).
- ADR-0002 — Ephemeral runners by default (the "what"; this ADR is
  the "how").
- ADR-0008 — ci-fleet as infra repo, one operator constraint.
- `ansible/roles/github_runner/templates/lifecycle.sh.j2` — the
  script.
- `ansible/roles/github_runner/templates/github-runner.service.j2` —
  the unit.
- ARC: <https://github.com/actions/actions-runner-controller>.
