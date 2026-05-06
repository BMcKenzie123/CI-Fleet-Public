# 0001 — LXD over Docker for runner containers

- **Status:** accepted
- **Date:** 2026-04-27

## Context

`app-1` is a single bare-metal box: i9-9900K (8C/16T), 128 GB RAM, run
by a single operator. It already hosts production services on the host
network — including the prod Postgres at `10.0.0.2`, Prometheus, Grafana,
and other internal tools. There is no second host, no Kubernetes
cluster, no team to operate one.

The trigger for this project was the GitHub-hosted Actions bill: the
org burned through its monthly minutes on routine PR builds, and the
queue stalled work for hours at a time. Self-hosted runners on `app-1`
are the obvious lever — there's plenty of headroom — but they need an
isolation primitive that:

- Keeps job code off the prod network (T1 in SECURITY.md).
- Supports nested Docker for the `services:`/`docker build` workloads
  in our existing CI.
- Stays operable by one person who already manages this host.

The same operator already runs Ansible playbooks against `app-1` from a
separate dev repo, so any choice that fits cleanly into Ansible
conventions costs less to operate than one that drags in a new control
plane.

Two practical primitives:

1. **Docker containers** with the actions-runner-controller pattern adapted
   to a single host, or hand-rolled with `docker run`.
2. **LXD system containers**, each running systemd and the runner agent as
   a service.

## Decision

Use LXD system containers as the runner primitive. Define profiles for
`ci-light` and `ci-heavy`. The `ci-heavy` profile sets
`security.nesting: true` so jobs that need Docker-in-CI can run.

## Consequences

### Positive

- Runners look like small VMs: systemd, full init, persistent service
  units. Operationally familiar — `lxc exec`, `journalctl`, etc.
- Nested Docker works cleanly with `security.nesting`. No layered
  workarounds (DinD-over-Docker, sysbox).
- Resource limits are first-class on the profile (`limits.cpu`,
  `limits.memory`). No `--cpus` flag soup.
- Each container has its own kernel namespaces (PID, network, mount, UTS),
  which is what the threat model actually needs.

### Negative

- LXD is less ubiquitous than Docker. Onboarding a new operator costs an
  hour of "here's how `lxc` differs from `docker`".
- Cold-start is slower than a fresh Docker container (~3-5s vs. ~1s). For
  ephemeral runners that's measurable but acceptable; jobs queue, they
  don't time out.
- `security.nesting` widens kernel surface for `ci-heavy`. Documented as a
  trade-off (SECURITY.md T7).

### Neutral

- LXD storage pools (zfs / btrfs / dir) need a deployment choice. Default
  to `dir` for simplicity; revisit if disk I/O becomes a bottleneck.

## Alternatives considered

### Option A — Docker with hand-rolled lifecycle

Each runner is a Docker container started by a systemd unit. Workable, but:

- Nesting is awkward: `--privileged` is too broad; sysbox adds a kernel
  module dependency the host doesn't otherwise need.
- Containers without systemd make "runs the actions-runner agent as a
  service that restarts after the ephemeral exit" more fiddly.
- Profile-style declarative resource limits don't exist; they live on the
  `docker run` command line.

### Option B — Actions Runner Controller (ARC) on a single-node k3s

Production-grade autoscaling. But a kube cluster is dramatic overkill for
a single host serving one org, and the operational burden (etcd, CNI,
cert rotation) is permanent. Revisit if we ever spread across hosts.

### Option C — Per-job ephemeral VMs (firecracker, cloud-hypervisor)

Strongest isolation. Complexity is large: image baking, vsock plumbing,
boot-time tuning. Threat model doesn't justify it at this scale —
namespaces + nftables + ephemeral containers are sufficient for what
we're protecting against.

## References

- LXD profiles: <https://documentation.ubuntu.com/lxd/en/latest/profiles/>
- ARC: <https://github.com/actions/actions-runner-controller>
