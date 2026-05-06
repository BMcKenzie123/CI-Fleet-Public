# `lxd_bridge`

Declarative LXD-managed bridges. Drives bridge state from the
`lxd_bridges` inventory variable; creates missing bridges, updates
config that has drifted from the declared state, and integrates with
the host firewall (UFW) so cross-bridge traffic isn't silently dropped.

Substrate manages substrate-declared bridges only. Pre-existing bridges
not listed in `lxd_bridges` (e.g. `lxdbr0`, the operator's
`walled-garden`) are left untouched.

## Bridge spec

Each entry in `lxd_bridges` is a dict:

| Field              | Required | Default     | Maps to LXD key             |
|--------------------|----------|-------------|------------------------------|
| `name`             | yes      | —           | network name                 |
| `description`      | no       | —           | `user.description`           |
| `ipv4_address`     | yes      | —           | `ipv4.address`               |
| `ipv4_nat`         | no       | `true`      | `ipv4.nat`                   |
| `ipv4_dhcp`        | no       | `false`     | `ipv4.dhcp`                  |
| `ipv4_dhcp_ranges` | no       | —           | `ipv4.dhcp.ranges` (when DHCP)|
| `ipv6_address`     | no       | `none`      | `ipv6.address`               |
| `dns_mode`         | no       | `none`      | `dns.mode`                   |
| `dns_domain`       | no       | —           | `dns.domain`                 |
| `firewall_zone`    | no       | —           | `user.firewall_zone` (Phase 5)|

`firewall_zone` is stored as a `user.*` config key on the bridge so
Phase 5's nftables role can read it back without a separate
inventory mapping. Declaring it now avoids a retrofit later.

## Idempotency model

For each declared bridge, the role:

1. `lxc network show <name>` to read current state as YAML.
2. Computes the set of `key=value` pairs we want to be set.
3. For each diverging key, runs `lxc network set <name> <key> <value>`.

Keys we do **not** declare are left alone. This means the role won't
clobber an out-of-band tweak the operator has applied (e.g.
`bridge.mtu`); the trade-off is that operator-set values silently
override declared ones if the operator and inventory disagree on a key
we don't manage. For the keys we do manage, declared state wins on
every apply.

## Firewall integration

The role applies UFW allow rules for each managed bridge:

```text
ufw allow in on <bridge>
ufw allow out on <bridge>
ufw route allow in on <bridge>
ufw route allow out on <bridge>
```

Without these, an active UFW silently drops bridge traffic — Phase 1's
manual `ufw allow … on lxdbr-ci` was the workaround that this role
replaces. The role auto-detects:

- **UFW active** → apply the four rules per bridge (idempotent via
  `community.general.ufw`).
- **Bare nftables, no UFW** → warn that bridge traffic may be
  filtered by host nftables rules outside substrate's management.
- **Neither active** → succeed silently (operator chose no firewall).

Activity is decided by parsing `ufw status` for `Status: active`.
On Ubuntu, UFW is a one-shot that programs rules and exits, so the
systemd unit reports inactive even when rules are loaded —
`systemctl is-active ufw` would skip rule application on a healthy
host. ADR-0011 has the longer story.

ADR-0011 covers why this lives in `lxd_bridge` rather than a separate
firewall role.

## Variables

| Variable                       | Default            | Description                              |
|--------------------------------|--------------------|------------------------------------------|
| `lxd_bridges`                  | `[]`               | List of bridge specs (see above).        |
| `lxd_bridge_defaults`          | (see defaults.yml) | Per-field defaults applied if omitted.   |
| `lxd_bridge_manage_firewall`   | `true`             | Set false to skip UFW integration.       |

## Example inventory

```yaml
lxd_bridges:
  - name: lxdbr-ci
    description: "ci-fleet workload bridge"
    ipv4_address: "10.50.0.1/24"
    ipv4_nat: true
    ipv4_dhcp: true
    ipv4_dhcp_ranges: "10.50.0.100-10.50.0.200"
    ipv6_address: none
    dns_mode: managed
    dns_domain: ci.lxd
    firewall_zone: ci
```

## Dependencies

None. Substrate playbook orchestrates ordering (`lxd_host` first).

## Status

Phase 2 — implemented.
