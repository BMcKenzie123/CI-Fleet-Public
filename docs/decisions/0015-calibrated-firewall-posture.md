# 0015 — Calibrated firewall posture: default-allow with prod-deny

- **Status:** accepted
- **Date:** 2026-04-28

## Context

Phase 5 is the gate before the runner fleet picks up workloads from
public repos (or even private repos with external contributors). The
threat model in `SECURITY.md` enumerates eight scenarios; the one
that actually matters for shaping firewall posture is T1 — _malicious
job tries to reach prod_ — backed by T5 — _job tries to read another
concurrent job's secrets_.

Two postures are common in CI sandboxing:

1. **Default-allow with explicit denies.** The runner can reach the
   internet via NAT; specific destinations (prod CIDRs, host
   management IPs) are denied. Most jobs work as-is; a misconfigured
   rule is the failure mode.
2. **Default-deny with explicit allowlist (egress allowlisting).**
   The runner can reach _nothing_ except an allowlist (typically
   `api.github.com`, `pypi.org`, `registry.npmjs.org`,
   `github.com:443/git`, package mirrors, container registries).
   Hostile job code is contained even if it has the runner IP, but
   the allowlist is a moving target — every new dependency that
   pulls from a CDN risks breaking CI until the operator updates
   the rule set.

Egress allowlisting is the right answer when the threat profile is
"random PR contributors from the public internet pulling in
arbitrary deps." This repo's actual threat profile is narrower:

- All consumers in the foreseeable future are private repos owned
  by the operator.
- "Hostile job code" means a compromised dependency the operator
  pulled in, not an attacker submitting a PR. Compromised
  dependencies attempting to phone home are still meaningfully
  contained by the prod-deny rules — they cannot reach internal
  infrastructure even if they reach the public internet.
- The operator-time cost of maintaining an egress allowlist (every
  new tool, every new mirror, every flaky CDN failover) is high
  and recurring. The benefit relative to default-allow with
  prod-deny, _given this threat profile_, is real but modest.

The calibration question is therefore not "which is more secure"
(default-deny is) but "which is more secure _given a finite
operator budget for ongoing rule maintenance_."

## Decision

The Phase 5 posture is **default-allow with explicit denies** for
the runners zone:

- **Internet egress allowed** via NAT through the host's primary
  interface. No allowlist.
- **Prod CIDRs denied** at the kernel via the `inet ci_fleet`
  table's FORWARD chain (`ci_isolated_destinations` from
  `group_vars/all/vars.yml`).
- **Peer-runner traffic denied** via
  `iifname == oifname == lxdbr-runners drop`.
- **Services-bridge traffic denied** by default; specific
  `(ip, port)` endpoints (auth-helper today, turbo-cache in
  Phase 6) are allow-listed in `nft_allowed_endpoints`.

Default-deny / egress allowlisting is **explicitly out of scope**.
This ADR exists to record the calibration so a future operator who
is uncertain whether to add an allowlist has the rationale and the
rejection in writing rather than re-deriving it.

The posture is **not permanent**. If the threat profile changes —
the fleet starts taking PRs from external contributors, or a
compromised dependency successfully exfiltrates non-public data
through a permitted egress path — egress allowlisting moves back on
the table as a Phase-N+1 hardening step. ADR-0014's bridge split
makes that change additive: runners are already on a dedicated
zone, so an egress allowlist applies cleanly to that zone alone.

## Consequences

### Positive

- **Low operator overhead.** No allowlist to maintain. New deps and
  new mirrors don't break CI overnight.
- **Prod is protected at the kernel.** The most consequential
  threat (T1) is mitigated by drop rules that don't depend on
  application-level checks.
- **The decision is reviewable.** This ADR is the place to come
  back to when the threat profile shifts, instead of "let's
  re-derive whether we need an allowlist."

### Negative

- **A compromised dependency that wants to exfiltrate to the public
  internet succeeds.** No firewall posture short of default-deny
  prevents that, and we are explicitly choosing not to pay the
  default-deny cost. The compensating control is that the
  dependency cannot reach _internal_ data (T1 is closed), and the
  blast radius is limited to whatever the job process itself has
  access to (workflow secrets for that job).
- **Future re-tightening is operator work.** The longer the fleet
  runs default-allow, the more job code may grow to assume
  unrestricted egress. Reverting later means audit + allowlist
  build.

### Neutral

- The verification workflow
  (`.github/workflows/network-isolation-verify.yml`) tests the
  posture as written: positive paths to the internet and to
  auth-helper, negative paths to prod and to peer runners. If the
  posture changes, the workflow changes with it.

## Alternatives considered

### Option A — Egress allowlisting (default-deny)

Drop everything from runners → world by default. Allow-list a
small set of hosts (api.github.com, github.com, pypi.org,
registry.npmjs.org, package mirrors, container registries) by
hostname or by `dst-set`. Maximum containment for compromised job
code. Rejected for now — the maintenance cost dominates the
incremental security benefit at this fleet size and threat
profile. Re-evaluate when the threat profile changes (see
"Decision" above).

### Option B — Default-allow with no denies

Skip nftables entirely; rely on routing alone. Trivially simple
but T1 fails: a runner with a route to `10.0.0.0/24` can reach
prod Postgres directly. Rejected — defeats the entire purpose of
ADR-0003.

### Option C — Per-runner egress allowlists, dynamically generated
from workflow YAML

Inspect each workflow's declared dependencies and synthesize an
allowlist per job. The "right" answer at scale; wildly
disproportionate for one operator and six runners. Rejected as
over-engineering.

## References

- `SECURITY.md` — T1 (prod reachability) and T5 (lateral
  movement); the threat-model section this ADR is calibrated
  against.
- ADR-0003 — the network segmentation decision this ADR refines.
- ADR-0014 — the bridge split that scopes this posture cleanly to
  the runners zone.
- `ansible/inventory/production/group_vars/all/vars.yml` —
  `ci_isolated_destinations` and `ci_isolated_endpoints` (the
  prod-deny list this posture leans on).
