# Network segmentation

Allow/deny matrix enforced by nftables on `app-1`. The CI bridge is the
sandbox; the prod subnet (Postgres at `10.0.0.2`, internal APIs) and
host management IPs are off-limits regardless of what job code tries.
See [ADR-0003](../decisions/0003-network-segmentation.md) and
[SECURITY.md](../../SECURITY.md) (T1).

```mermaid
flowchart TB
    subgraph host["app-1 host"]
        direction TB

        NFT["nftables<br/>table inet ci_fleet"]

        subgraph mgmt["host mgmt + prod services"]
            HOSTSVC["host services<br/>(Prometheus, Grafana, etc.)"]
            PROD["prod 10.0.0.0/24<br/>Postgres @ 10.0.0.2:5432<br/>internal APIs, etc."]
        end

        subgraph cibridge["lxdbr-ci (10.50.0.0/24)"]
            direction TB
            HELPER["auth-helper<br/>10.50.0.5:8080"]
            CACHE["turbo-cache<br/>10.50.0.20:3000"]
            RUNNERS["runner LXCs<br/>10.50.0.100+"]
        end

        ETH0["eth0<br/>(uplink)"]
    end

    INET[("internet")]

    RUNNERS -- "tcp/8080 — accept" --> HELPER
    RUNNERS -- "tcp/3000 — accept" --> CACHE
    RUNNERS -- "egress via NAT — accept" --> ETH0
    ETH0 -- "NAT" --> INET

    RUNNERS -. "DROP (forward)" .-> PROD
    RUNNERS -. "DROP (forward)" .-> HOSTSVC
    INET -. "DROP (inbound to bridge)" .-> RUNNERS

    NFT -.- cibridge

    classDef drop stroke:#c33,stroke-dasharray:4 4,color:#c33
    class PROD drop
    class HOSTSVC drop
```
