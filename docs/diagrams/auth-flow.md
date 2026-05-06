# Auth flow

Sequence for a single ephemeral runner registering against the org and
running one job. The GitHub App private key never leaves the
auth-helper container; runners only see 60-second registration tokens.
See [ADR-0005](../decisions/0005-github-app-over-pat.md) for the
rationale.

```mermaid
sequenceDiagram
    autonumber

    participant SD as systemd<br/>(on host)
    participant R as Runner LXC<br/>(actions-runner)
    participant H as auth-helper LXC<br/>(holds App private key)
    participant GH as GitHub API
    participant App as GitHub App<br/>(ci-fleet-mgr)

    SD->>R: start runner unit (fresh container)
    R->>H: POST /registration-token<br/>{class: light}
    H->>H: read App private key<br/>(mounted from Vault)
    H->>App: sign JWT (10 min exp)
    H->>GH: POST /app/installations/:id/access_tokens<br/>(JWT bearer)
    GH-->>H: installation token (≤ 1 h TTL)
    H->>GH: POST /orgs/:org/actions/runners/registration-token<br/>(install token)
    GH-->>H: registration token (60 s TTL)
    H-->>R: { token, expires_at }

    R->>GH: config.sh --url --token --ephemeral<br/>--runnergroup ci-fleet --labels ...
    GH-->>R: registered

    R->>GH: poll for job
    GH-->>R: assigned 1 job
    R->>R: run job
    R->>GH: report result, deregister (--ephemeral)
    R-->>SD: exit 0

    SD->>SD: ExecStopPost: recycle LXC writable layer
    Note over SD,R: systemd Restart=always → loop back to step 1
```
