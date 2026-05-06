# Adding a tenant

Adding a tenant to the substrate is an inventory-only edit plus a
per-tenant playbook (one new file). Substrate roles iterate
`tenants` and pick up the new keys; cross-tenant default-deny is
generated automatically. See [ADR-0021](../decisions/0021-multi-tenant-substrate.md)
for the model.

## Decide the contract first

Before touching code, settle:

- **Tenant name.** Lower-case, short, no underscores. The name
  appears in the `tenant: <name>` Prometheus label, the bridge
  name (`lxdbr-<tenant>` ≤ 15 chars per IFNAMSIZ — see ADR-0014),
  and the host state directory (`/var/lib/ci-fleet/<tenant>/`).
- **Bridge layout.** One `role: workload` bridge minimum. A
  `role: services` bridge is optional; tenants without one (e.g.
  `bots`) skip the in-tenant catch-all drop and rely on cross-
  tenant default-deny + NAT egress.
- **Subnets.** Don't overlap with `10.50.0.0/24` (`lxdbr-ci`),
  `10.50.1.0/24` (`lxdbr-runners`), `10.50.2.0/24` (`lxdbr-bots`),
  `10.0.0.0/24` (prod), or any host-network range. Convention is
  `10.50.<N>.0/24` for the workload bridge.
- **Isolation policy.** What CIDRs must this tenant's workload
  bridge NOT reach? Usually `10.0.0.0/24` (prod) at minimum.
- **In-tenant services allowlist.** What endpoints inside this
  tenant's services bridge may the workload bridge reach? Empty
  list is fine — bots tenant does this today.
- **Per-instance role.** Does the new tenant want a `bot_runner`-
  style per-instance role (one LXC per slot, with state mount and
  node_exporter)? If yes, copy the `bot_runner` shape; if no
  (e.g. one shared LXC), write a workload-specific role.

## Edit `tenants.yml`

Add a new key under `tenants`:

```yaml
tenants:
  ci:    { … existing … }
  bots:  { … existing … }

  forecast:                                       # NEW tenant
    bridges:
      - name: lxdbr-forecast
        description: "forecast.tf workload bridge"
        ipv4_address: "10.50.3.1/24"
        ipv4_nat: true
        ipv4_dhcp: true
        ipv4_dhcp_ranges: "10.50.3.10-10.50.3.250"
        ipv6_address: none
        dns_mode: managed
        dns_domain: forecast.lxd
        firewall_zone: forecast
        role: workload

    profiles:
      - name: forecast-runner
        description: "forecast.tf runner: 2 vCPU / 4GB RAM"
        config:
          security.nesting: "false"
          limits.cpu: "2"
          limits.memory: "4GB"
        devices:
          eth0:
            type: nic
            nictype: bridged
            parent: lxdbr-forecast

    isolated_destinations:
      - 10.0.0.0/24
    isolated_endpoints:
      - { ip: 10.0.0.2, port: 5432 }
      - { ip: 10.0.0.2, port: 22 }
    services_allowlist: []

    runners:                # or bots, or any per-tenant instance list
      - name: forecast-01
      - name: forecast-02
```

Then surface the instance list at the all-scope (one line near
the bottom of `tenants.yml`):

```yaml
runners:  "{{ tenants.ci.runners | default([]) }}"
bots:     "{{ tenants.bots.bots | default([]) }}"
forecasters: "{{ tenants.forecast.runners | default([]) }}"   # NEW
```

## Write the per-tenant playbook

Mirror `runners.yml` / `bots.yml`:

```yaml
# ansible/playbooks/forecast.yml
- name: Deploy forecast tenant
  hosts: app1
  connection: local
  become: true
  tags: [forecast]
  tasks:
    - name: Apply forecast_runner role per declared slot
      ansible.builtin.include_role:
        name: forecast_runner
      vars:
        forecast_name: "{{ item.name }}"
      loop: "{{ forecasters }}"
      loop_control:
        label: "{{ item.name }}"
```

Wire it into `site.yml`:

```yaml
- name: Forecast
  ansible.builtin.import_playbook: forecast.yml
```

(Order: substrate → workloads → observability. Per-tenant
playbooks go between substrate and observability so
`prometheus_targets` picks them up.)

## Write the per-instance role

If the tenant uses a per-instance role, copy `bot_runner` and
adapt:

- Validate the substrate-declared profile is present.
- Ensure host state directory.
- Create the LXC with substrate profiles + per-instance state mount.
- Include `node_exporter` inline (so the host scrape pool picks
  it up).

## Discovery + deny matrix happen automatically

Re-applying `lxd-substrate.yml --diff` will:

- Materialise the new bridge, profile, and per-tenant nftables
  block (drop isolated CIDRs, accept any allowlist entries, drop
  catch-all to in-tenant services if present).
- Add cross-tenant default-deny rules between every existing
  tenant's bridges and the new tenant's bridge(s) — both
  directions, automatically.

Re-applying `observability.yml --diff` will:

- Add the new tenant's instance LXCs to `file_sd_targets.json`
  with `tenant: forecast` label, once the instances are running
  and have eth0 IPs.

## Verify

After substrate apply:

```bash
# 1. Bridge + profile exist with the declared config.
lxc network show lxdbr-forecast
lxc profile show forecast-runner

# 2. nftables shows the new tenant's in-tenant block + every
#    cross-tenant pair touching the new tenant.
sudo nft list table inet ci_fleet

# 3. From a CI runner, attempting to reach the new tenant's
#    bridge gateway must be dropped (cross-tenant deny).
gh workflow run network-isolation-verify.yml
```

After per-tenant playbook apply:

```bash
# 4. The new tenant's LXCs exist and have node_exporter answering.
lxc list | grep forecast
lxc exec forecast-01 -- curl -fsS http://127.0.0.1:9100/metrics | head -1

# 5. From inside one of the new LXCs, prod is unreachable.
lxc exec forecast-01 -- bash -c \
  '! timeout 3 bash -c "echo > /dev/tcp/10.0.0.2/5432"' \
  && echo "ok: prod denied"

# 6. From inside one of the new LXCs, the existing CI tenant is
#    unreachable (cross-tenant default-deny).
lxc exec forecast-01 -- bash -c \
  '! timeout 3 bash -c "echo > /dev/tcp/10.50.0.5/8080"' \
  && echo "ok: cross-tenant deny holds"
```

## Removing a tenant

Mirror the bridge removal procedure (substrate adds and updates;
removal is operator-owned):

1. Delete the tenant key from `tenants.yml`.
2. Delete the per-tenant playbook.
3. Manually destroy the LXCs (`lxc delete <name> --force`) and
   the network (`lxc network delete lxdbr-<tenant>`).
4. Manually drop the UFW rules added by substrate
   (`sudo ufw delete allow in on lxdbr-<tenant>` etc.).
5. Re-apply `lxd-substrate.yml` so the nftables table no longer
   carries the now-removed tenant's per-tenant block + the cross-
   tenant pairs touching it.

This is conservative on purpose — accidental tenant deletion via
inventory typo would otherwise destroy everyone's LXCs at once.
