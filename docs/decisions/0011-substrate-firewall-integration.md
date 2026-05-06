# 0011 — `lxd_bridge` owns UFW integration

- **Status:** accepted
- **Date:** 2026-04-27

## Context

Phase 1 verification on `app-1` exposed a footgun: with UFW active,
`lxd network create lxdbr-ci …` succeeds and `lxc launch` succeeds, but
*containers attached to the new bridge cannot reach the internet*
because UFW drops forwarded traffic on the new interface by default.
Phase 1's RUNBOOK.md bootstrap section called for these manual
commands after creating the bridge:

```bash
sudo ufw allow in on lxdbr-ci
sudo ufw allow out on lxdbr-ci
sudo ufw route allow in on lxdbr-ci
sudo ufw route allow out on lxdbr-ci
sudo ufw reload
```

A bridge without these rules looks alive (`lxc network show` is happy)
but isn't usable. That asymmetry — bridge declared in one place, host
firewall sympathy declared in another — is the kind of split that
silently rots until a fresh-host rebuild fails an hour after midnight.

Two designs handle this declaratively:

1. **Bundle UFW rules into `lxd_bridge`.** The role that creates the
   bridge also applies the UFW rules each declared bridge needs.
2. **Spin off a sibling `host_firewall` role.** Substrate calls
   `lxd_bridge` and then `host_firewall` (or `host_firewall_ufw`),
   passing the list of bridges to allow. Each bridge appears in two
   places, but each role does one thing.

Phase 5 will land a separate `nftables_ci` role for cross-bridge
isolation (drop traffic from `lxdbr-ci` to `10.0.0.0/24`, etc.). That
work is genuinely a different concern from "let containers reach the
internet" — it's *security policy* on top of the *connectivity
baseline* — so the question isn't "should there be a firewall role at
all" but "where should the UFW connectivity rules live."

## Decision

`lxd_bridge` owns the UFW integration for the bridges it manages.

Concretely, the role auto-detects the host firewall and:

- **UFW active**: applies four allow rules per declared bridge
  (`allow in`, `allow out`, `route allow in`, `route allow out`,
  all on the bridge interface name). Idempotent via
  `community.general.ufw`.
- **No UFW, but a non-empty `nft list ruleset`**: warns the operator
  that bridge traffic may be filtered by raw nftables and that
  substrate does not yet manage that. Phase 5 will Ansible-ize.
- **Neither active**: succeeds silently. Operator chose no host
  firewall.

`firewall_zone` is a free-form string field on the bridge spec,
stored as `user.firewall_zone` on the LXD network object. Phase 5's
`nftables_ci` reads this back to scope cross-bridge policy without
inventory duplication.

## Consequences

### Positive

- **A bridge is useful by default.** `lxd_bridges` declares
  `lxdbr-ci`, substrate applies, the bridge can reach the internet.
  No "now go run these UFW commands" footnote. The class of bug that
  produced commit `fda9f65`'s bootstrap section can't reappear.
- **Two-line addition** for a future bridge: declare it in
  `lxd_state.yml`, re-apply substrate. UFW rules follow.
- **No cross-role state.** A separate `host_firewall` role would have
  needed to know which interface names exist; bundling avoids passing
  that list around.

### Negative

- **`lxd_bridge` knows about UFW.** That's a slight violation of
  single-responsibility — a "pure" bridge primitive shouldn't reach
  outside its own LXD namespace. We accept it because the alternative
  is broken-by-default. The locality of concern (bridge ↔ its host
  firewall sympathy) is tight enough that the coupling pays for
  itself in fewer footguns.
- **No knob to skip UFW per-bridge.** All declared bridges get the
  same four rules. We chose not to surface a per-bridge `manage_ufw`
  field because the per-host knob (`lxd_bridge_manage_firewall`) is
  enough for the realistic edge case (a host running a custom
  firewall stack, where the operator opts out of UFW for the whole
  role).

### Neutral

- The `firewall_zone` field is declared but not consumed yet. It
  exists so Phase 5 isn't a retrofit on every existing bridge.
  Carrying an unused field on the spec is cheap; bolting it on later
  would mean editing every existing tenant's declaration.

## Alternatives considered

### Option A — `host_firewall_ufw` sibling role

Cleaner separation: `lxd_bridge` does LXD, `host_firewall_ufw` does
host firewall. Both consume `lxd_bridges` to know which interfaces
to allow. Rejected for the reasons above (broken-by-default if you
forget the second role; substrate's whole point is to make
broken-by-default impossible).

### Option B — Phase 5's `nftables_ci` owns everything

Replace UFW with a custom `inet ci_fleet` nftables table from day
one. Most powerful long-term, but Phase 5's concern is *isolation*
(deny traffic from CI to prod), not *connectivity* (allow traffic
through bridges). Combining them now means re-implementing what
UFW already does and shipping it before we've proven we need it.
Defer until Phase 5 actually needs the table; until then, the UFW
rules are the connectivity baseline, and Phase 5 layers the deny
policy on top.

### Option C — Document the manual UFW commands in RUNBOOK.md

What Phase 1 did. Worked exactly as well as you'd expect — the
"Bootstrap" section sat in `RUNBOOK.md` accumulating manual steps
until Phase 2 needed it gone. Rejected as a long-term answer
exactly because it's the failure mode this ADR is for.

## References

- ADR-0003 — network segmentation (the policy layer Phase 5 owns).
- ADR-0008 — repo scope (why substrate exists).
- ADR-0010 — substrate vs. workload layering (the parent ADR).
- `ansible/roles/lxd_bridge/tasks/firewall_ufw.yml` — the
  implementation.
- Phase 1's RUNBOOK.md "Bootstrap" section (now removed; commit
  `fda9f65` introduced it).
