# 0021 — Multi-tenant substrate model

- **Status:** accepted
- **Date:** 2026-04-29

## Context

Phases 1–7 deployed an isolated, observable CI runner fleet on
`app-1`. The substrate (LXD bridges, profiles, nftables policy)
was shaped around a single tenant: one flat `lxd_bridges` list,
one flat `lxd_profiles` list, a top-level `runners` list, and
CI-specific isolation/allowlist scalars in `group_vars/all/vars.yml`
(`ci_isolated_destinations`, `ci_fleet_services_allowlist`,
`ci_bridge_*`).

ADR-0008 already framed the repo as "infrastructure-as-code for
app-1" rather than "the CI fleet's own repo," and ADR-0014's bridge
naming convention (`lxdbr-<workload>` rather than
`lxdbr-<subsystem>-<workload>`) anticipated the substrate being
shared with future tenants. But the actual data model still
encoded the assumption that the CI fleet was the only consumer.

A second tenant is now landing: a TF2 trading bot fleet
(`autobot-fork-of-fork`). Its operational shape:

- Six bot LXCs, each running a long-lived trading agent.
- Per-bot state (Steam session caches, inventory snapshots) that
  must survive LXC restarts.
- Outbound HTTPS to Steam / community-market APIs over NAT.
- No need to reach the CI tenant's services (auth-helper,
  turbo-cache, etc.) and absolutely no need to reach prod.
- Bot software install (the trading agent itself, secrets, config)
  is owned by the autobot repo. ci-fleet's job is the substrate
  layer underneath: the bridge, the profile, the LXC slot, and the
  node_exporter for host-side observability.

Three options were on the table:

1. **Two independent ci-fleet-shaped repos.** Copy the substrate
   layout, change names, accept the drift. Cheapest commit-wise,
   most expensive to operate — every shared concern (nftables
   policy, observability handoff, bridge naming) drifts.
2. **Bolt the bot fleet onto the existing single-tenant inventory.**
   Add a third bridge to `lxd_bridges`, a fifth profile to
   `lxd_profiles`, a `bots:` list at the all-scope. Cheapest
   commit-wise of the in-place options, but the role-internal
   shape (`nft_runners_zone`, `nft_services_zone`, the implicit
   "there is one workload zone and one services zone") doesn't
   generalise. Two more tenants and the role becomes a knot of
   special-cases.
3. **Generalise the substrate to host N tenants.** One inventory
   shape (`tenants` keyed by tenant), one substrate, per-tenant
   policy compiled from the inventory dict. Higher commit cost up
   front; subsequent tenants are inventory-only (no role changes).

This ADR chooses option 3.

## Decision

Restructure the substrate into a tenant-keyed inventory shape and
generalise the substrate roles to iterate over tenants.

### Inventory shape

`group_vars/lxd_hosts/tenants.yml` becomes the single source of
truth. The top-level key is `tenants`, a dict keyed by tenant
name. Each tenant declares:

- `bridges` — full LXD bridge specs the substrate manages on this
  tenant's behalf. Each bridge carries a `role: services|workload`
  tag (services bridges host the in-tenant accept allowlist;
  workload bridges are the source of restricted egress).
- `profiles` — full LXD profile specs the substrate manages on
  this tenant's behalf.
- `isolated_destinations` — CIDRs the workload bridge in this
  tenant must not reach (per-tenant; usually the prod subnet).
- `isolated_endpoints` — defence-in-depth per-endpoint drop
  declarations (subset of `isolated_destinations`).
- `services_allowlist` — `(description, daddr, dport)` entries the
  workload bridge may reach in this tenant's services bridge.
  Empty list for tenants without a services bridge.
- An instance list (`runners` for ci, `bots` for bots, …) — the
  per-tenant playbook iterates this.

Substrate roles (`lxd_bridge`, `lxd_profile`, `nftables`) still
consume flat `lxd_bridges` / `lxd_profiles` lists; those are
derived from the tenant dict via the `tag_tenants` Jinja filter
(`ansible/filter_plugins/tenants.py`), with each entry stamped
with its originating tenant.

### Per-tenant playbook entry points

One playbook per tenant: `runners.yml` (ci tenant, pre-existing),
`bots.yml` (bots tenant, new). Each iterates its tenant's
instance list and applies the tenant-specific role
(`github_runner` for runners, `bot_runner` for bots). `site.yml`
imports both between substrate and observability so a full apply
handles every tenant.

### nftables generalisation

`nftables_ci` is renamed to `nftables` (the table name itself
stays `ci_fleet` for backwards compat). The role iterates over
`tenants` via two filters:

- `tenant_workload_bridges` — yields one entry per workload bridge,
  carrying its tenant's isolated CIDRs, allowlist, and in-tenant
  services bridge (if any). Drives the in-tenant policy block:
  drop isolated CIDRs, accept allowlist, drop everything else to
  the in-tenant services bridge.
- `tenant_bridge_pairs` — yields every `(src_bridge, dst_bridge)`
  pair where src and dst are in different tenants. Drives the
  cross-tenant default-deny matrix: one drop rule per pair.

Adding a tenant adds rules; removing a tenant removes them. No
operator ever edits the matrix by hand.

### Bot-tenant substrate-only scope

The bot_runner role and bots.yml playbook handle:

- LXC creation on `lxdbr-bots`,
- per-bot host state directory (`/var/lib/ci-fleet/bots/<name>/`)
  bind-mounted as `/var/lib/bot` inside the container,
- node_exporter install for host-side scraping.

They explicitly do NOT install bot software, Steam credentials,
bot config, or the bot agent's systemd unit. The autobot repo
owns those, layered on top of the substrate slots.

### Per-instance state isn't a profile concern

The `bot-runner` profile declares the bridge attachment and
resource caps but does NOT declare the per-bot bind-mount or the
per-bot IPv4 address. LXD profiles are shared across every
container that uses them; the mount source has to differ per bot,
so declaring one source in the profile would force every bot LXC
to share one host directory. Per-instance IP has the same
constraint — declaring `ipv4.address` in the shared profile would
pin every bot LXC to the same address, which fails LXD's
duplicate-address check. Per-instance state and per-instance IP
both belong on the per-instance role's `devices:` block, not the
profile. (The auth-helper precedent is the single-instance shape:
its profile is only ever attached to one LXC, so the IP can live
on the profile. Bots have a one-profile-many-instances shape and
therefore must use instance-level overrides.)

### Tenant IP allocation strategy

Each tenant bridge owns a /24, and the address space inside that
/24 is tiered so static-assigned long-lived workloads, static-
reserved slots, the DHCP dynamic pool, and an ops-debug band do
not overlap. Industry-standard layout, applied uniformly across
tenants:

```
.1            Gateway (LXD bridge address)
.2-.9         Reserved (future tenant-internal infra)
.10-.49       Static-assigned per-instance (long-lived workloads)
.50-.99       Static-assigned reserved (future workloads)
.100-.200     DHCP pool (dynamic / ephemeral instances)
.201-.254     Reserved for ops debug
```

Per-bridge realisation:

- **`lxdbr-ci`** (10.50.0.0/24) — services tier. Auth-helper at
  .5, github-runner-exporter at .6, turbo-cache at .20. DHCP pool
  100-200 for any future scraper-style workload.
- **`lxdbr-runners`** (10.50.1.0/24) — workload tier. Static band
  .10-.49 reserved (no static runners yet). DHCP pool retained at
  the existing 10-250 — narrowing it would force lease renewal
  against running runner LXCs and is out of scope for Phase 8a;
  the tighten-to-100-250 step lands when a static runner first
  appears on this bridge.
- **`lxdbr-bots`** (10.50.2.0/24) — workload tier. Static
  bot-01..bot-06 at .10-.15. DHCP pool 100-200, presently unused
  (see DHCP known issue below).

Adding a long-lived workload to a tenant bridge takes the next
free address in the .10-.49 band. Running out of static addresses
means at least 40 long-lived workloads on one bridge, which is
beyond any tenant's projected size; the .50-.99 reserved band
absorbs that growth without renumbering the existing tier.

#### Static-IP for bot tenant — DHCP known issue

The bot tenant (Phase 8a) uses static IPs for bot-01..bot-06
rather than DHCP. This is a pivot from the original Phase 8a
design (which had bots receive DHCP leases the same way runner
LXCs do today on `lxdbr-runners`), forced by an unresolved
defect: dnsmasq on `lxdbr-bots` does not respond to DHCP
requests from attached LXCs.

Diagnostic state at the time of pivot:

- `bot-01` sends `DHCPDISCOVER` on the bridge (visible in `tcpdump
  -i lxdbr-bots port 67 or port 68`); no `DHCPOFFER` is ever
  emitted by the bridge's dnsmasq.
- The bridge is otherwise functional. With a manually assigned
  IP (`lxc exec bot-01 -- ip addr add 10.50.2.10/24 dev eth0`),
  the LXC pings the gateway in <1ms and reaches the public
  internet in ~20ms via the bridge's NAT.
- `lxdbr-bots` dnsmasq config is byte-equivalent to
  `lxdbr-runners` dnsmasq config. The runners bridge issues
  leases without issue.
- Full bridge teardown and recreate (down → delete → re-apply
  `lxd-substrate.yml`) did not change the symptom.

The static-IP approach side-steps the bug: bot LXCs never request
a DHCP lease, so the broken DHCP path is never exercised. The
underlying defect is deferred to Phase 8.x as an investigation
item (tracked alongside ADR-0014's "Known limitations" patch
queue). Resolving it in the future is purely additive — the
.100-.200 DHCP pool on `lxdbr-bots` is already declared in
inventory and ready for ephemeral bot-tenant workloads once the
bug is fixed; the static slots in .10-.49 stay where they are.

### Cross-tenant default-deny is automatic

The cross-tenant matrix is generated from the tenant dict, not
authored. The role tests both directions of every pair, so any
new tenant is automatically isolated from every existing tenant
the moment substrate apply completes. There is no "remember to
add a deny rule" step.

### What this ADR does NOT decide

- Phase 8b — runner autoscaling on top of this substrate. That's
  a separate PR. The substrate generalisation here is the
  prerequisite (autoscaling will add and remove LXCs in the ci
  tenant's fleet without changing tenants-vs-tenant policy).
- Per-bridge / per-tenant rate limiting, QoS, or traffic shaping.
  Out of scope for the threat model.
- Bot software lifecycle. Owned by the autobot repo.
- Root cause of the `lxdbr-bots` DHCP defect. Deferred to a
  Phase 8.x cleanup item; the static-IP pivot above unblocks
  Phase 8a without requiring a fix.

## Consequences

### Positive

- **Adding a tenant is inventory-only.** Declare `tenants.<name>`
  and re-apply substrate. Bridge, profile, and policy land in
  one re-apply. Cross-tenant deny is automatic.
- **Cross-tenant isolation is structural.** The deny matrix is
  generated from the dict; an operator forgetting a rule is no
  longer a failure mode.
- **Substrate roles stay generic.** `lxd_bridge`, `lxd_profile`,
  `nftables` don't grow per-tenant special cases; they consume
  the derived flat lists or iterate the tenant dict directly.
- **Existing CI tenant config is byte-equivalent.** Phase 8a
  apply against `app-1` is a no-op for the CI fleet; only the
  bots-tenant adds materialise. Verified via `lxd-substrate.yml
  --check --diff` (operator-run after merge).
- **Observability splits cleanly.** Each target group in
  `file_sd_targets.json` carries a `tenant` label; dashboards and
  alerts that need to split metrics across tenants filter on it.

### Negative

- **More YAML to read at once.** `tenants.yml` is bigger than the
  three files it replaces. The trade is that the per-tenant
  blocks read top-to-bottom — each tenant's bridges, profiles,
  and policy live together rather than scattered across separate
  inventory files.
- **One filter plugin to maintain.** `filter_plugins/tenants.py`
  is the canonical translator between the tenant-keyed shape and
  the flat lists substrate roles consume. Schema changes (e.g.
  adding a per-tenant attribute) require touching it. Cost is
  low; the file is small and tested.
- **Cross-tenant deny rules grow O(N²) in tenant count.** Two
  tenants today = 4 rules. Five tenants = 20 rules. Five tenants
  is plenty before the rule count is a concern; if it ever
  becomes one, rule consolidation (e.g. one rule per source
  bridge, with the deny target being "any other tenant's bridges
  via a named set") is a future refactor — the policy semantics
  don't change.

### Neutral

- The `ci_fleet` table name is preserved. Existing references in
  ADR-0014, ADR-0016, RUNBOOK incident notes, and the firewall
  zone naming are still correct.
- The `nftables_ci` → `nftables` role rename is a directory move;
  Galaxy `role_name` updates; the role's function expands but
  the table it owns is the same.

## Alternatives considered

### Option A — Two independent ci-fleet-shaped repos

Copy the layout, change names, accept the drift. Cheapest in
commits today; most expensive in operations next quarter. Every
shared concern (nftables policy shape, observability handoff,
bridge naming convention, ADR vocabulary) would drift; bug fixes
and feature work would have to be ported by hand. Rejected — the
reason ci-fleet became "infrastructure-as-code for app-1"
(ADR-0008) was exactly to avoid this drift.

### Option B — Bolt the bot fleet onto the single-tenant inventory

Add `lxdbr-bots` to `lxd_bridges`, a `bot-runner` profile to
`lxd_profiles`, a `bots:` list at the all-scope. Update
`nftables_ci` to also read `bot_isolated_destinations` and a
hard-coded "bots zone is also a workload zone" lookup. Cheapest
in-place option. Rejected because the role-internal shape
(`nft_runners_zone`, `nft_services_zone`, the implicit single
workload zone) doesn't generalise — two more tenants and the
role becomes a knot of special-cases.

### Option C — Per-tenant separate inventories

Keep `lxd_state.yml` per tenant in separate group_vars
directories; play one tenant at a time. Conceptually clean but
substrate roles would need to iterate inventories rather than
data, and the cross-tenant deny matrix would need a meta-step to
assemble bridge names across inventories. Rejected — the
add-a-tenant cost is higher than option 3 (need to wire a new
inventory) and the cross-tenant matrix generation is awkward.

### Option D — Per-tenant nftables tables (one `inet bots`, one
`inet ci`)

Each tenant gets its own table; the cross-tenant matrix lives
in… some third table or in each tenant's table referencing the
others. Rejected — `nft -f` adds-or-replaces ONE named table
atomically; managing multiple tables introduces ordering
concerns (which table do we apply first?) without a clear
benefit. The single `ci_fleet` table is fine for the rule count
projected through the next handful of tenants.

## References

- ADR-0008 — repo scope as infrastructure-as-code for app-1.
- ADR-0010 — substrate vs. workload layering (the layer this ADR
  generalises).
- ADR-0011 — `lxd_bridge` owns UFW integration (already
  iterates over all declared bridges; unchanged by this ADR).
- ADR-0014 — bridge split for runner isolation (the precedent for
  the per-tenant `lxdbr-<workload>` naming convention; the
  IFNAMSIZ guard from there applies to `lxdbr-bots` at 10 chars).
- ADR-0015 — calibrated firewall posture (the threat-model framing
  this ADR's cross-tenant deny refines).
- ADR-0016 — nftables coexists with UFW (preserved by the
  generalisation; the table-level `nft -f` semantics are
  unchanged).
- `ansible/filter_plugins/tenants.py` — the tenant-shape ↔ flat-list
  translator.
- `ansible/inventory/production/group_vars/lxd_hosts/tenants.yml` —
  the source of truth.
- `ansible/roles/nftables/templates/ci-fleet.conf.j2` — the
  rendered ruleset (per-tenant block + cross-tenant matrix).
- `ansible/roles/bot_runner/` — per-instance bot LXC role.
- `ansible/playbooks/bots.yml` — bots tenant entry point.
- `docs/observability/PROMETHEUS_TARGETS.md` — tenant labels in
  the handoff artifact.
