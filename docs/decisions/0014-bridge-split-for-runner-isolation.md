# 0014 — Bridge split: services vs. runners

- **Status:** accepted
- **Date:** 2026-04-28

## Context

Phases 1–4 deployed auth-helper and a 6-runner fleet onto a single
LXD bridge, `lxdbr-ci` at `10.50.0.0/24`. That worked for
connectivity, but stacks the threat model on a single perimeter:

- The auth-helper holds the GitHub App private key. It is the most
  sensitive workload on `app-1` after the host itself.
- Runners execute job code that we treat as hostile (T1, T5 in
  `SECURITY.md`).
- nftables on a single bridge can express "drop runners → prod" but
  not "drop runners → auth-helper-on-this-same-bridge except port
  8080" without becoming a per-IP rule set indexed against DHCP
  leases. Per-IP rules tied to DHCP are exactly the kind of brittle
  policy ADR-0003 was supposed to keep us out of.
- T5 (peer-runner lateral movement) is hard to enforce on a shared
  bridge: any rule that drops bridge-to-bridge traffic where
  `iifname == oifname` also drops auth-helper → auth-helper, which
  isn't what we want.

LXD supports any number of bridges per host. nftables can scope
rules by `iifname` / `oifname`. Naming bridges by what they host
rather than by which subsystem owns the substrate (`lxdbr-runners`
vs `lxdbr-ci-runners`) lets policy be expressed as "from runners
zone, drop X / accept Y" — declarative, not per-IP. The substrate
is shared across ci-fleet and (future) bot-fleet, so a future
`lxdbr-bots` bridge follows the same pattern.

A manual test on `app-1` confirmed LXD refuses to rename a bridge
that has running clients attached. The migration therefore has to
be _add-alongside_, not _rename-in-place_.

## Decision

Split the workload network into two bridges, scoped by purpose:

- **`lxdbr-ci`** stays at `10.50.0.0/24`. Its `firewall_zone` moves
  from `ci` to `services`. It carries auth-helper today, the future
  turbo-cache, and any future scrapers. The name is kept (it's a
  stable, in-use bridge we don't want to rename).
- **`lxdbr-runners`** is added at `10.50.1.0/24` with
  `firewall_zone: runners`. The runner LXC fleet attaches here.
  `dns_domain` is `runners.lxd`.

Both bridges are NAT'd via the host. The `lxd_bridge` role's UFW
integration (ADR-0011) iterates over both, so the new bridge is
useful by default the moment substrate applies.

`lxdbr-ci` is **not renamed**. Auth-helper is **not migrated**: its
profile already references `lxdbr-ci` (now the services bridge) and
that is exactly where it belongs. The runner profiles (`ci-light`,
`ci-heavy`) move to `lxdbr-runners`. Existing runner LXCs are
recreated via `scripts/phase-5-migrate-runners.sh` since LXD does
not migrate the network of a running container when its parent
profile changes — and the runner fleet is already designed to be
ephemeral, so a recycle is cheap.

### Bridge naming and the IFNAMSIZ constraint

Linux network interface names have a 15-character limit
(`IFNAMSIZ` = 16 with null terminator); declaring a bridge whose
name exceeds 15 characters fails substrate apply with
`Network interface is too long (maximum 15 characters)`. The
`lxdbr-` prefix consumes 6 chars, leaving 9 chars for the workload
identifier. The first attempt at this ADR used `lxdbr-ci-runners`
(16 chars) and was rejected by the kernel during deploy; the name
was shortened to `lxdbr-runners` (13 chars). The shorter name also
reflects that the substrate is shared — bridges should be named
for what they host, not which subsystem owns the substrate. Future
bridges (e.g., `lxdbr-bots` for the bot fleet) follow the same
pattern.

## Consequences

### Positive

- **Per-zone policy is declarative.** `nftables_ci` reads
  `firewall_zone` from `lxd_bridges` and compiles rules without
  inferring intent from bridge names or DHCP leases. New "runner-
  like" workloads only need a bridge in the runners zone; no rule
  changes.
- **T5 isolation is now structurally addressable.** Peer-runner
  traffic is scoped to one bridge, so a future bridge-family rule
  or `br_netfilter` toggle can drop it without affecting
  auth-helper traffic on the services bridge. The first attempt at
  this — an `iifname == oifname == lxdbr-runners` rule in the
  `inet` forward hook — turned out not to enforce anything (see
  the limitation below); the topology, however, is the
  prerequisite for any of the proper fixes and that part stands.
- **Auth-helper IP is stable.** The services bridge keeps
  `10.50.0.5`, so workloads pointing at the helper (and the rules
  in `nftables_ci`) don't need to chase a renumbering.
- **Migration is reversible.** If something goes wrong, the runner
  profiles can be flipped back to `lxdbr-ci` and the runners
  recycled again. The new bridge can be deleted independently.

### Negative

- **Two bridges to reason about.** The mental model in
  `ARCHITECTURE.md` and the diagrams gain a box. Operators have to
  know which bridge a workload belongs to.
- **Subnet bookkeeping.** Reserved IPs (`10.50.0.5` for auth-helper)
  now sit in the services subnet; future allow-list endpoints
  should reuse that range. `nftables_ci`'s `nft_allowed_endpoints`
  is the single place those IPs are enforced.
- **One-time fleet recycle.** Existing runner LXCs are destroyed
  and recreated. No real workload was running through them yet, so
  this is acceptable; if a future bridge change is needed once the
  fleet is in production use, the rolling-recreate procedure should
  keep at least N–1 runners alive at all times.

### Neutral

- Internet egress is NAT'd via the host's primary interface for
  both bridges. UFW rules continue to permit forwarded traffic on
  each bridge interface (ADR-0011).

## Alternatives considered

### Option A — Rename `lxdbr-ci` → `lxdbr-services`, add `lxdbr-runners`

A clean conceptual model: every bridge name announces its zone.
Rejected after a manual test on `app-1`: LXD refuses to rename a
bridge that has running clients (`auth-helper`), and the
workaround (stop auth-helper, rename, restart) means a
deployment-time auth outage for a cosmetic gain. Add-alongside is
the production-grade pattern.

### Option B — Keep one bridge, enforce policy per-IP

Stay on `lxdbr-ci`, encode the auth-helper IP and the runner DHCP
range into nftables rules: drop runners→prod, drop runners→runners
(by source IP range), accept runners→`10.50.0.5:8080`. Rejected:
DHCP leases drift, a new auth-helper IP means a rule edit, and the
ruleset reads as a knot of magic addresses instead of a per-zone
policy. The whole point of bridging by zone is to keep the rules
readable.

### Option C — Per-runner network namespaces / per-runner bridges

Most isolation-pure: every runner gets its own bridge, peer
isolation falls out of the topology. Rejected as drastically
disproportionate for the fleet size (six runners) and the threat
profile (private repos, my own code). Bridge-level segmentation is
the cheap-and-correct equivalent.

## Known limitations

### Peer-runner isolation is not yet enforced (deferred to Phase 5.x)

The original Phase 5 ruleset included a peer-runner drop:

```nft
iifname "lxdbr-runners" oifname "lxdbr-runners" drop
```

The rule parses cleanly but never matches a packet. Traffic between
two containers attached to the same Linux bridge is forwarded at
L2 by the bridge code; the `inet` forward hook this rule lives in
only sees routed (L3) traffic. Verification on `app-1` confirmed
runner-to-runner connectivity was unaffected by the rule's
presence.

The rule was removed in the Phase 5 finalization patch — better to
have no rule than a rule that promises isolation it doesn't
deliver. T5 (peer-runner lateral movement) is, as of this ADR,
**not enforced** at the firewall layer; the runners bridge alone
is the boundary, and any runner can reach any other runner over
its IP.

Two structural fixes are viable; both have tradeoffs and want
proper testing before they land:

1. **Bridge-family table.** nftables supports a `bridge` family
   that hooks into the bridge's own forwarding path. A rule like
   `iif "lxdbr-runners" oif "lxdbr-runners" drop` in `bridge
   filter forward` would catch the L2-bridged peer traffic. Risk:
   a too-broad rule here can break ARP/DHCP for runners and
   silently drop substrate traffic. Needs a working rollback
   plan.
2. **`net.bridge.bridge-nf-call-iptables=1`.** Routes bridged
   traffic through the inet hooks too, after which the original
   `inet` rule would work. Risk: the sysctl is host-global and
   affects every other bridge on the box (`lxdbr0`,
   `walled-garden`, future bridges); enabling it tail-couples
   substrate to anything else using bridges on this host.

A Phase 5.x patch will pick one (likely option 1, scoped to the
runners bridge) and ship it with the verification workflow's
peer-runner test moved from `SKIPPED` to `FAIL EXPECTED`.

The `network-isolation-verify.yml` workflow flags the
peer-runner test as `SKIPPED` with a note pointing here, so the
gap is visible on every run instead of looking like a passing
check.

## References

- ADR-0003 — network segmentation policy (the layer this ADR
  refines).
- ADR-0011 — `lxd_bridge` owns UFW integration (already iterates
  over all declared bridges).
- ADR-0015 — calibrated firewall posture (the threat-model framing
  that gates this).
- ADR-0016 — nftables coexists with UFW (the implementation choice
  that follows from this).
- `ansible/inventory/production/group_vars/lxd_hosts/lxd_state.yml`
  — both bridges and the updated profiles.
- `scripts/phase-5-migrate-runners.sh` — one-time fleet recycle.
- `ansible/roles/nftables_ci/templates/ci-fleet.conf.j2` — the
  rendered ruleset, with the inline note flagging the peer-runner
  gap.
