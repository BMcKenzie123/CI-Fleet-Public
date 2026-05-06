# `nftables`

Renders and applies the `inet ci_fleet` nftables table that enforces
the substrate's multi-tenant workload isolation. Phase 5 introduced
the table for the (then) single CI tenant; Phase 8a (ADR-0021)
generalised it to iterate over the `tenants` inventory dict and emit
both per-tenant in-tenant policy and a cross-tenant default-deny
matrix.

The role used to be named `nftables_ci`; the rename reflects the
broader scope. The table itself is still called `ci_fleet` (stable
name; ADR-0016 references it and the Phase 5 incident note in
`RUNBOOK.md` calls it out).

## What it enforces

For each tenant with a `role: workload` bridge:

| From                    | To                                                | Action |
|-------------------------|---------------------------------------------------|--------|
| `<tenant>` workload bridge | each `tenants.<tenant>.isolated_destinations[*]` CIDR | drop |
| `<tenant>` workload bridge | each `tenants.<tenant>.services_allowlist[*]`         | accept |
| `<tenant>` workload bridge | the in-tenant `role: services` bridge (any other dst) | drop |

Plus one rule per cross-tenant bridge pair:

| From                    | To                                                | Action |
|-------------------------|---------------------------------------------------|--------|
| any bridge in tenant A  | any bridge in tenant B (A ≠ B)                    | drop |

The chain's default policy is `accept`, so everything not matched —
notably internet egress via NAT and host-level UFW-managed traffic —
falls through unchanged. Tenants without a `role: services` bridge
(e.g. the bots tenant in Phase 8a) skip the in-tenant catch-all
drop; their workloads still reach the internet via NAT egress, but
cannot reach any other tenant's bridges (cross-tenant deny).

### Peer-workload isolation is not enforced here

Traffic between two LXCs on the same bridge is bridged at L2, so it
never reaches the `inet` forward hook this table installs into. An
earlier revision shipped an `iifname == oifname` drop on the runners
bridge — it parsed and loaded fine but never matched any packets.
The rule was removed to avoid implying isolation that doesn't
exist. ADR-0014 has the deferred plan (bridge-family rule or
`br_netfilter`); the limitation generalises across tenants.

## Inputs

The role reads from inventory rather than role-scope vars; the
`tenants` dict in `group_vars/lxd_hosts/tenants.yml` is the single
source of truth. Two derived lists feed the template:

| Default                  | Source                                 | Description                                                                         |
|--------------------------|----------------------------------------|-------------------------------------------------------------------------------------|
| `nft_workload_bridges`   | `tenants \| tenant_workload_bridges`   | Per-bridge inputs for the in-tenant policy block (one entry per workload bridge). |
| `nft_bridge_pairs`       | `tenants \| tenant_bridge_pairs`       | Every cross-tenant bridge pair (one drop rule each).                              |

Other knobs:

| Variable          | Default                              | Description                                                |
|-------------------|--------------------------------------|------------------------------------------------------------|
| `nft_table_name`  | `ci_fleet`                           | Name of the inet table.                                    |
| `nft_config_path` | `/etc/nftables.d/ci-fleet.conf`      | Where the rendered ruleset is written.                     |

## Persistence

`nftables.service` loads `/etc/nftables.conf` on boot. The role
appends `include "/etc/nftables.d/*.conf"` to that file (idempotent),
so the rendered ruleset is loaded on host reboot. UFW and LXD
reprogram their runtime rules after nftables.service starts, so all
three coexist in the live ruleset.

## Apply path

The role applies its own table into the running ruleset with
`nft -f /etc/nftables.d/ci-fleet.conf`. `nft -f` adds-or-replaces
the `inet ci_fleet` table without touching anything else, so UFW's
iptables-nft tables and LXD's `ip nat` rules are preserved. We
deliberately do **not** use `systemctl reload nftables`: that
rebuilds the live ruleset from `/etc/nftables.conf` only and wipes
UFW + LXD runtime rules — see the Phase 5 incident note in
`RUNBOOK.md`.

## Idempotency

- Re-runs that produce identical config are no-ops; the template
  module skips placement when the rendered bytes match on-disk.
- The `validate: nft -c -f %s` argument syntax-checks the rendered
  file before placement; a malformed template fails the task without
  overwriting the live config.
- The `nft -f` apply task is gated on the template task reporting
  changed, so a clean re-run reports `0 changed`.
- `nft_workload_bridges` and `nft_bridge_pairs` are pure functions
  of `tenants`; the rendered output is stable across re-applies on
  unchanged inventory.

## Coexistence with UFW

UFW continues to manage host-level ingress/egress on the bridge
interfaces (allow in/out, route allow in/out). This role only adds
deny rules in the FORWARD chain that constrain workload-zone traffic.
`nft list ruleset` shows both UFW's tables and `inet ci_fleet`
side-by-side. See [ADR-0016](../../../docs/decisions/0016-nftables-coexists-with-ufw.md).

## Dependencies

- `lxd_bridge` — declares the bridges this role's rules reference.
  Substrate orders `lxd_bridge` before `nftables` so bridge interface
  names exist before the rules are loaded.

## Where it fits

Substrate calls this role last, after `lxd_profile`, in
`ansible/playbooks/lxd-substrate.yml`. Once substrate apply
completes, every tenant's workload bridge has the per-tenant policy
in effect, and cross-tenant traffic is dropped by the structural
matrix.
