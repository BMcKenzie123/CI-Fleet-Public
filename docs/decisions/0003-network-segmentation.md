# 0003 — Network segmentation via dedicated bridge + nftables

- **Status:** accepted
- **Date:** 2026-04-27

## Context

`app-1` already runs production services on the host network: the prod
Postgres at `10.0.0.2`, Prometheus, Grafana, and a handful of internal
admin endpoints on management IPs. Putting CI runners on the same
network would let any compromised job — and "any compromised job"
includes anything an external PR author can submit — reach prod
Postgres directly with the operator's connectivity. The threat model
(SECURITY.md T1) explicitly defends against that.

LXD supports multiple bridges. nftables is already present on the host
for other purposes, and the operator's existing Ansible playbooks in
the dev repo already manage nftables rules with a known pattern;
extending that pattern to a CI-specific table is mechanical.

## Decision

Create a dedicated LXD bridge `lxdbr-ci` on subnet `10.50.0.0/24`. Attach
all CI containers (auth-helper, turbo-cache, runners) to this bridge and
no other.

Enforce isolation via nftables rules in a `ci_fleet` table:

| Source     | Destination                  | Action |
|------------|------------------------------|--------|
| `lxdbr-ci` | `10.0.0.2:5432` (prod Postgres) | drop |
| `lxdbr-ci` | `10.0.0.0/24` (rest of prod) | drop   |
| `lxdbr-ci` | host management IPs          | drop   |
| `lxdbr-ci` | `10.50.0.5:8080` (helper)    | accept |
| `lxdbr-ci` | `10.50.0.20:3000` (cache)    | accept |
| `lxdbr-ci` | internet (NAT via host)      | accept |
| anywhere   | inbound to `lxdbr-ci`        | drop   |

Verified by `scripts/verify-isolation.sh`, which runs from inside a
runner container and asserts each row of the matrix.

## Consequences

### Positive

- Compromised job code cannot reach prod, period. Drop is enforced by the
  kernel, not by application-level checks.
- Auth-helper and turbo-cache are reachable on tightly-scoped ports only.
- The runners cannot reach each other (egress-only bridge policy), so
  cross-job lateral movement is closed off.
- Rule set is small enough to audit by reading.

### Negative

- A misconfigured rule can either silently allow prod access (worst case)
  or break CI (annoying but obvious). Mitigated by the verification script
  and a molecule test (Phase 7).
- Reserved IPs (`10.50.0.5`, `10.50.0.20`) are coupled into nftables
  rules. Renumbering requires editing both the LXD config and the
  nftables role together. Documented in the role README.

### Neutral

- All CI traffic to the internet is NAT'd via the host's primary
  interface. Existing host-level firewall rules apply unchanged.

## Alternatives considered

### Option A — Default bridge + per-container iptables

Reuse `lxdbr0`. Add per-container egress filters. Workable but: the rule
set lives on the containers, which are ephemeral; rules must be re-applied
on every boot. Easier to get wrong.

### Option B — VLAN tagged interface

Create an 802.1Q VLAN on the host's NIC, route CI traffic through it,
firewall at an upstream router. More moving parts (host network config,
upstream router config) for no security gain over an in-host bridge +
nftables.

### Option C — Calico / Cilium network policies

Designed for Kubernetes; no Kubernetes here. Overkill.

## References

- nftables docs: <https://wiki.nftables.org/wiki-nftables/index.php/Main_Page>
- LXD networking: <https://documentation.ubuntu.com/lxd/en/latest/networks/>
