# 0016 — nftables `inet ci_fleet` table coexists with UFW

- **Status:** accepted
- **Date:** 2026-04-28

## Context

ADR-0011 picked UFW as the host firewall manager and pinned the
`lxd_bridge` role to apply `allow in/out` and `route allow in/out`
per declared bridge. That gave the fleet a "useful by default"
connectivity baseline — fresh-host bootstrap creates a bridge,
substrate applies, containers reach the internet. UFW is simple,
familiar to anyone who has admin'd Ubuntu, and ADR-0011 explicitly
treats it as the connectivity baseline.

Phase 5 needs something UFW cannot cleanly express: workload-level
isolation that varies per source bridge.

- UFW's per-interface allow rules are coarse: `ufw allow in on
  lxdbr-runners` either lets the bridge through or doesn't.
- UFW does have user-rule support (`/etc/ufw/before.rules`,
  `/etc/ufw/after.rules`), but they're iptables syntax and
  hand-rolled custom chains in a UFW-managed file are exactly the
  kind of out-of-band edits the rest of substrate is trying to
  eliminate.
- The actual rules we need (drop runners → prod CIDRs, drop
  runners → peer-runners, accept runners → specific service
  endpoints) read most cleanly as a small, dedicated nftables table
  with `iifname` / `oifname` matches.

Two designs handle this:

1. **Replace UFW with a hand-managed nftables ruleset.** Take over
   the entire host firewall. Maximally clean policy. Maximum blast
   radius if the substrate run breaks (host SSH, prod traffic, all
   gone).
2. **Keep UFW; add a dedicated `inet ci_fleet` nftables table
   alongside it.** UFW continues to handle host-level allow rules;
   `nftables_ci` adds a separate table that only contains
   workload-isolation drops/accepts in the FORWARD chain.

The kernel runs both tables happily — they live in separate netfilter
"tables" and the FORWARD chain hooks evaluate each independently. UFW
under the hood is `iptables-nft`, so its rules are also nftables rules,
just in different tables (`filter`, `nat`, `mangle`); our `inet
ci_fleet` table doesn't collide.

## Decision

Add a dedicated `inet ci_fleet` table managed by the new
`nftables_ci` role. UFW stays as the host firewall manager, owned
by ADR-0011's `lxd_bridge` role. The two are deliberately separate
concerns:

- **UFW (lxd_bridge / ADR-0011)** — host-level connectivity
  baseline. Allow forwarded traffic on each bridge interface.
  Continues to manage host SSH, host eth0, etc.
- **`inet ci_fleet` (nftables_ci / this ADR)** — workload-level
  isolation. Drop runners → prod, drop peer-to-peer on the runners
  bridge, accept specific allow-listed services endpoints. Default
  policy on this table's FORWARD chain is `accept`, so anything
  not matched by an explicit drop or accept falls through to UFW's
  decision.

The role does not modify UFW's tables or files. It adds
`include "/etc/nftables.d/*.conf"` to `/etc/nftables.conf`
(idempotent) so the rendered ruleset is loaded by `nftables.service`
at boot. Boot ordering means UFW and LXD reprogram their own
runtime rules after `nftables.service` starts, so all three layers
coexist in the live ruleset.

The role applies its table at runtime with
`nft -f /etc/nftables.d/ci-fleet.conf`, which adds-or-replaces the
`inet ci_fleet` table without touching anything else in the
running ruleset. The role deliberately does **not** call
`systemctl reload nftables`: that command rebuilds the live
ruleset from `/etc/nftables.conf` + `/etc/nftables.d/*.conf` only,
which destroys UFW's iptables-nft tables and LXD's `ip nat`
rules — see the Phase 5 incident note in `RUNBOOK.md`.

`nft list ruleset` after a substrate apply must show both UFW's
tables and `inet ci_fleet`. If it doesn't, something has gone
wrong — that's the verification.

## Consequences

### Positive

- **Smallest blast radius.** A bug in `nftables_ci` cannot lock
  the operator out of the host: UFW still owns SSH and host eth0.
- **Two layers, two responsibilities.** UFW does what UFW is good
  at (per-interface allow); nftables does what nftables is good at
  (per-iifname/oifname/dst-CIDR drops). Each layer is small enough
  to read.
- **Re-using UFW's existing wiring.** ADR-0011 already iterates
  over `lxd_bridges` and applies UFW rules. The new
  `lxdbr-runners` bridge is picked up automatically; no second
  source of truth.
- **Apply path is targeted.** `nft -f` adds-or-replaces only the
  named table; UFW's tables and LXD's NAT rules are untouched.
  (We learned not to use `systemctl reload nftables` the hard way
  in Phase 5 — RUNBOOK.md has the incident note.)

### Negative

- **Two firewall managers on one host.** Operators have to know
  that the host firewall is bipartite: UFW for host-level allow,
  `inet ci_fleet` for workload-level deny. Documented in
  RUNBOOK.md ("Network isolation").
- **Two places to look when a packet is dropped.** A connectivity
  bug means inspecting both `ufw status verbose` and `nft list
  table inet ci_fleet`. Mitigated by the verification workflow,
  which catches regressions before they confuse a debugging
  session.
- **Persistence depends on `/etc/nftables.conf`.** The role
  appends an include directive there. If the operator removes the
  line out-of-band, the rules don't reload after reboot. The role
  re-applies the line on every run, so the fix is "re-run
  substrate."

### Neutral

- The role's `validate: nft -c -f %s` argument syntax-checks the
  rendered file before placement. UFW has no equivalent for its
  before.rules edits — yet another reason not to bury workload
  policy there.

## Alternatives considered

### Option A — Replace UFW with hand-managed nftables

Pull the UFW dependency, take over the entire host firewall in
substrate. Cleanest single-source policy. Rejected: too large a
blast radius for one ADR, drops the "useful by default"
connectivity baseline that ADR-0011 was specifically about, and
forces every future ADR that adds host-level rules to deal with
the whole `inet filter` + `inet nat` stack instead of a small,
purpose-built table.

### Option B — Add the deny rules to UFW's `/etc/ufw/before.rules`

Keep one firewall manager. Hand-roll the iptables rules in the
hook UFW provides for "stuff that runs before UFW's own rules."
Rejected: out-of-band-feeling iptables in a UFW-owned file is
exactly the configuration drift substrate is trying to make
impossible. The rules also can't be written declaratively against
the `lxd_bridges` data — they'd have to be hand-edited every time
a bridge is added.

### Option C — Add the deny rules to UFW user rules
(`ufw deny from <CIDR> to <CIDR>`)

UFW supports `from`/`to` CIDR rules natively. Rejected because
UFW's source/destination model doesn't capture `iifname == oifname`
(the peer-runner case) cleanly, and adding interface matching
through UFW's `proto`/`interface` fields is awkward enough that
the result reads worse than the dedicated nftables table.

## References

- ADR-0003 — network segmentation policy (the layer this ADR
  implements).
- ADR-0011 — `lxd_bridge` owns UFW integration (the connectivity
  baseline this ADR layers atop).
- ADR-0014 — bridge split (the topology this ADR's rules reference).
- ADR-0015 — calibrated posture (the threat-model framing).
- `ansible/roles/nftables_ci/` — the implementation.
- nftables wiki: <https://wiki.nftables.org/wiki-nftables/index.php/Main_Page>
