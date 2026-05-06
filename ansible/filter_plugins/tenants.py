# Phase 8a (ADR-0021): generalize substrate to host multiple tenants.
#
# Tenants are declared as a dict keyed by tenant name (see
# group_vars/lxd_hosts/tenants/*.yml). Each tenant owns a set of LXD
# bridges, profiles, and a workload list. Substrate roles still
# consume the flat lists `lxd_bridges` / `lxd_profiles`; the filters
# below derive those flat lists from the per-tenant declarations and
# tag each entry with the tenant it came from so downstream policy
# (notably the nftables role) can scope rules per tenant without
# having to re-walk the structure.

from __future__ import annotations

import ipaddress


def _flatten_tagged(tenants, attr):
    """Flatten tenants[*][attr] into one list, tagging each entry with
    the tenant it came from. Returns a list of dicts; each dict is the
    original entry shallow-copied with a `tenant` key added.

    The tag flows through into the downstream consumers (lxd_bridge,
    lxd_profile, nftables); existing keys on entries are preserved
    unchanged. If two tenants declare a `tenant` key explicitly, this
    filter overwrites it — substrate owns that field.
    """
    if not isinstance(tenants, dict):
        raise TypeError(
            "tag_tenants: expected a dict keyed by tenant name, "
            "got {0!r}".format(type(tenants).__name__)
        )
    out = []
    for tenant_name, tenant_data in tenants.items():
        if not isinstance(tenant_data, dict):
            raise TypeError(
                "tag_tenants: tenant {0!r} is not a dict".format(tenant_name)
            )
        for entry in tenant_data.get(attr, []) or []:
            if not isinstance(entry, dict):
                raise TypeError(
                    "tag_tenants: tenant {0!r} {1!r} entry is not a dict"
                    .format(tenant_name, attr)
                )
            tagged = dict(entry)
            tagged["tenant"] = tenant_name
            out.append(tagged)
    return out


def tag_tenants(tenants, attr):
    return _flatten_tagged(tenants, attr)


def tenant_workload_bridges(tenants):
    """Return [{tenant, bridge_name, isolated_destinations,
    services_allowlist, services_bridge_name|None}, ...] for every
    bridge declared as `role: workload` in `tenants`.

    Used by the nftables role to render per-tenant policy without
    importing the full tenant dict into the template. A tenant with
    no `role: workload` bridge contributes nothing — the policy model
    only constrains bridges flagged as the workload-of-record."""
    if not isinstance(tenants, dict):
        raise TypeError(
            "tenant_workload_bridges: expected a dict, got {0!r}"
            .format(type(tenants).__name__)
        )
    out = []
    for tenant_name, tenant_data in tenants.items():
        bridges = tenant_data.get("bridges", []) or []
        services = next(
            (b for b in bridges if b.get("role") == "services"),
            None,
        )
        for b in bridges:
            if b.get("role") != "workload":
                continue
            out.append({
                "tenant": tenant_name,
                "bridge_name": b["name"],
                "isolated_destinations":
                    tenant_data.get("isolated_destinations", []) or [],
                "services_allowlist":
                    tenant_data.get("services_allowlist", []) or [],
                "services_bridge_name":
                    services["name"] if services else None,
            })
    return out


def tenant_bridge_pairs(tenants):
    """Return [{src_tenant, src_bridge, dst_tenant, dst_bridge}, ...]
    for every pair of bridges in DIFFERENT tenants.

    The nftables template emits one drop rule per pair to enforce
    cross-tenant default-deny: a workload on tenant A's bridge must
    never reach a workload on tenant B's bridge, regardless of
    in-tenant policy. Same-tenant pairs are excluded — the in-tenant
    runners→services drop in nftables already handles those."""
    if not isinstance(tenants, dict):
        raise TypeError(
            "tenant_bridge_pairs: expected a dict, got {0!r}"
            .format(type(tenants).__name__)
        )
    flat = []
    for tenant_name, tenant_data in tenants.items():
        for b in tenant_data.get("bridges", []) or []:
            flat.append((tenant_name, b["name"]))
    out = []
    for src_tenant, src_bridge in flat:
        for dst_tenant, dst_bridge in flat:
            if src_tenant == dst_tenant:
                continue
            out.append({
                "src_tenant": src_tenant,
                "src_bridge": src_bridge,
                "dst_tenant": dst_tenant,
                "dst_bridge": dst_bridge,
            })
    return out


def tenant_cross_tenant_allows(tenants):
    """Return [{description, src_tenant, src_bridge, dst_tenant,
    dst_bridge, dst_ips, dport}, ...] for every entry across tenants'
    `cross_tenant_allowlist` blocks.

    The nftables template emits one accept rule per entry, ordered
    BEFORE the cross-tenant default-deny matrix. This is the only
    sanctioned mechanism for cross-tenant traffic in the substrate;
    a tenant that needs to reach another tenant's workload declares
    it here, with the source bridge, destination bridge, the specific
    destination IPs allowed, and the port. Adding a tenant or
    expanding an exception is a tenant-local edit; the role never
    sees the structure.

    Schema, on each entry within `tenants[<src>].cross_tenant_allowlist`:
        - description: str  (rendered as a comment in the ruleset)
          dst_tenant:  str  (must exist in `tenants`)
          dst_ips:     list[str]  (e.g. ["10.50.2.10", "10.50.2.11"])
          dport:       int

    The src_tenant is implicit (the tenant declaring the entry). The
    src_bridge is the workload bridge of src_tenant (cross-tenant
    egress originates on the workload side). The dst_bridge is
    resolved per-IP from the destination tenant's bridges by subnet
    containment — a destination IP that lives on the dst_tenant's
    services bridge (e.g. auth-helper at 10.50.0.5 on lxdbr-ci) is
    matched to that bridge, not blindly to the workload bridge. IPs
    inside one input entry that resolve to different bridges are
    split into one output entry per bridge so each rendered nftables
    rule pins iifname/oifname/daddr correctly. Source tenants without
    a workload bridge raise; destination IPs not contained by any of
    the dst_tenant's bridge subnets raise.
    """
    if not isinstance(tenants, dict):
        raise TypeError(
            "tenant_cross_tenant_allows: expected a dict, got {0!r}"
            .format(type(tenants).__name__)
        )

    def _workload_bridge_name(tenant_name, tenant_data):
        for b in tenant_data.get("bridges", []) or []:
            if b.get("role") == "workload":
                return b["name"]
        raise ValueError(
            "tenant_cross_tenant_allows: tenant {0!r} has no workload "
            "bridge; cross-tenant rules require one on each side"
            .format(tenant_name)
        )

    def _bridge_for_ip(tenant_name, tenant_data, ip):
        addr = ipaddress.ip_address(ip)
        for b in tenant_data.get("bridges", []) or []:
            cidr = b.get("ipv4_address")
            if not cidr or "/" not in cidr:
                continue
            if addr in ipaddress.ip_interface(cidr).network:
                return b["name"]
        raise ValueError(
            "tenant_cross_tenant_allows: dst_ip {0!r} is not contained "
            "by any bridge subnet of tenant {1!r}".format(ip, tenant_name)
        )

    out = []
    for src_tenant, src_data in tenants.items():
        for entry in src_data.get("cross_tenant_allowlist", []) or []:
            if not isinstance(entry, dict):
                raise TypeError(
                    "tenant_cross_tenant_allows: tenant {0!r} entry is "
                    "not a dict".format(src_tenant)
                )
            dst_tenant = entry["dst_tenant"]
            if dst_tenant not in tenants:
                raise ValueError(
                    "tenant_cross_tenant_allows: tenant {0!r} declares "
                    "cross-tenant allow to unknown tenant {1!r}"
                    .format(src_tenant, dst_tenant)
                )
            src_bridge = _workload_bridge_name(src_tenant, src_data)
            grouped = {}
            order = []
            for ip in entry["dst_ips"]:
                bridge = _bridge_for_ip(
                    dst_tenant, tenants[dst_tenant], ip)
                if bridge not in grouped:
                    grouped[bridge] = []
                    order.append(bridge)
                grouped[bridge].append(str(ip))
            for bridge in order:
                out.append({
                    "description": entry.get("description", ""),
                    "src_tenant": src_tenant,
                    "src_bridge": src_bridge,
                    "dst_tenant": dst_tenant,
                    "dst_bridge": bridge,
                    "dst_ips": grouped[bridge],
                    "dport": int(entry["dport"]),
                })
    return out


class FilterModule(object):
    def filters(self):
        return {
            "tag_tenants": tag_tenants,
            "tenant_workload_bridges": tenant_workload_bridges,
            "tenant_bridge_pairs": tenant_bridge_pairs,
            "tenant_cross_tenant_allows": tenant_cross_tenant_allows,
        }
