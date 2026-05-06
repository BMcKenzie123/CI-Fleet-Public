# Adding a new bridge

Adding a substrate-managed bridge means editing one file
(`tenants.yml`), reviewing the change, and re-applying substrate.
This page walks through adding a new bridge **inside an existing
tenant** — for example, splitting the bots tenant into a
`lxdbr-bots-services` companion to `lxdbr-bots`. Adding a whole
new tenant is a richer change; see
[adding-a-tenant.md](adding-a-tenant.md) for that path.

## Decide the contract first

Before touching code, settle:

- **Tenant.** Which tenant owns the bridge? `tenants.<tenant>.bridges`
  is where it lands.
- **Role.** `services` (in-tenant accept destination) or `workload`
  (source of restricted egress). Most new bridges are workload
  bridges; the services role typically has one per tenant.
- **Subnet.** Must not overlap with any existing bridge subnet —
  `10.50.0.0/24` (`lxdbr-ci`), `10.50.1.0/24` (`lxdbr-runners`),
  `10.50.2.0/24` (`lxdbr-bots`), `10.0.0.0/24` (prod), or any
  other host-network range. Pick from RFC1918 with room to grow.
- **DHCP / static IPs.** Substrate supports either. Workloads on
  `lxdbr-ci` use DHCP within a declared range plus static reservations
  (auth-helper at `10.50.0.5`, turbo-cache at `10.50.0.20`); copy
  that pattern unless you have a reason not to.
- **DNS.** `dns_mode: managed` lets containers on the bridge resolve
  each other by hostname (`<container>.<dns_domain>`). `none` skips
  this. Pick `managed` unless you have an external resolver.
- **`firewall_zone`.** Free-form string the `nftables` role can use
  for filtering. Useful values mirror the tenant name: `ci`,
  `bots`, `forecast`, etc. — one zone per logical tenant.

## Edit `tenants.yml`

```yaml
tenants:
  ci:
    bridges:
      - name: lxdbr-ci
        # … existing entry, unchanged …
      - name: lxdbr-runners
        # … existing entry, unchanged …
      - name: lxdbr-ci-extra            # NEW
        description: "ci-fleet extra workload bridge"
        ipv4_address: "10.50.3.1/24"
        ipv4_nat: true
        ipv4_dhcp: true
        ipv4_dhcp_ranges: "10.50.3.100-10.50.3.200"
        ipv6_address: none
        dns_mode: managed
        dns_domain: ci-extra.lxd
        firewall_zone: ci-extra
        role: workload
```

The `tenant` field is added automatically when substrate derives
the flat `lxd_bridges` list (see ADR-0021); you don't write it by
hand.

## Dry-run, review, apply

```bash
# Dry-run — diff should show only the new bridge being created.
ansible-playbook -i ansible/inventory/production \
  ansible/playbooks/lxd-substrate.yml --check --diff

# Open a PR. The bridge is a substrate primitive; review applies.
# After merge:
ansible-playbook -i ansible/inventory/production \
  ansible/playbooks/lxd-substrate.yml --tags lxd-bridge
```

Substrate creates the LXD network, applies the four UFW allow rules
(if UFW is active on the host), and reports `changed=N`. Re-running
should report `changed=0`.

## Verify

```bash
# 1. Bridge exists with the declared config.
lxc network show lxdbr-bot

# 2. UFW shows allow rules on the new interface.
sudo ufw status | grep lxdbr-bot

# 3. A throwaway container on the new bridge can NAT to the internet.
lxc launch ubuntu:noble bridge-test
lxc config device add bridge-test eth0 nic nictype=bridged parent=lxdbr-bot
lxc exec bridge-test -- curl -s https://example.com >/dev/null && echo OK
lxc delete bridge-test --force
```

If step 3 fails but step 2 shows the rules, the host has additional
nftables policy that's filtering the new interface. See ADR-0011 and
the warning the role emits when bare nftables is detected.

## Wire it up to a workload

A bridge by itself doesn't do anything useful. The workload pattern is:

1. Add a profile under the same `tenants.<tenant>.profiles` list
   whose `eth0` device's `parent` is the new bridge.
2. The workload role references the profile by name.

For example, the bots tenant's existing wiring looks like:

```yaml
# tenants.yml
tenants:
  bots:
    profiles:
      - name: bot-runner
        devices:
          eth0:
            type: nic
            nictype: bridged
            parent: lxdbr-bots

# Workload role's lxd_container task
profiles: [default, bot-runner]
```

That's the contract. The workload never names the bridge directly.

## Removing a bridge

1. Delete the bridge entry from `tenants.yml`.
2. *Substrate does not currently delete bridges* — managing
   substrate-declared resources only means it adds and updates, but
   leaves removal to the operator. Run `lxc network delete <name>`
   manually after confirming nothing references it. (A future
   refactor may add `state: absent` semantics; until then, the
   operator owns deletion.)
3. Any UFW rules added by substrate for the bridge are not
   auto-removed. Run `sudo ufw delete allow in on <name>` etc.,
   manually.

This is a deliberate conservative choice — accidental deletion of a
declared bridge by an inventory typo would take every workload on it
offline.
