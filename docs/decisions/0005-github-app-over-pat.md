# 0005 — GitHub App over Personal Access Token

- **Status:** accepted
- **Date:** 2026-04-27

## Context

To register a self-hosted runner, you need a **runner registration token**
(60-second TTL). To mint one, you authenticate to the GitHub API with
something. Two practical options:

1. A **Personal Access Token (classic or fine-grained)** with the
   appropriate scope, stored on the host.
2. A **GitHub App** installed on the org, with the App's private key
   stored on the host. The host signs JWTs, exchanges them for
   installation tokens, and uses those to mint registration tokens.

The fleet replaces a GitHub-hosted setup whose monthly minutes the org
just burned through; routine PR builds queued for hours. The new setup
needs to be obviously cheaper to operate, and that includes the
credential model. With a single operator on `app-1`, a PAT scoped to
that operator is a single point of fragility: if they leave or rotate
their account, the entire fleet — running ephemeral runners that
register every job — drains to zero with no path back without manual
intervention. Runners are ephemeral, so they re-register *every job*,
making credential availability and rate-limit surface a hot-path
concern, not a once-a-day concern.

The operator's existing Ansible playbooks in the dev repo already
template installation-token flows for other GitHub App-backed
automations, so the JWT → installation-token → action-token chain is
not new code to learn — it's a pattern to reuse.

## Decision

Use a GitHub App named `ci-fleet-mgr`, installed on the org with these
permissions and nothing else:

- **Organization → Self-hosted runners:** Read and write.
- **Organization → Actions:** Read.
- **Webhook events:** `workflow_job` (for monitoring; for autoscaling
  later).

The App's private key is stored vaulted (Ansible Vault + age) and mounted
only into the `auth-helper` container at deploy time. Auth-helper
implements the JWT → installation token → registration token chain.

## Consequences

### Positive

- Credentials are **system-bound, not user-bound.** When an operator
  leaves, the fleet doesn't go down with their PAT.
- Permissions are scoped to exactly what's needed. A stolen App key buys
  the attacker the ability to register runners and read Actions metadata
  — nothing more. No repo access, no user impersonation, no write to
  source.
- Registration tokens auto-rotate every 60 seconds. Installation tokens
  rotate every hour. The operator never holds a long-lived registration
  credential.
- This is the pattern GitHub itself recommends for org-runner automation.

### Negative

- More moving parts: the App must be created and installed; the helper
  service must be implemented and deployed; rotation procedure has more
  steps.
- The App private key is a single high-value credential. Treated as such
  (vaulted, isolated container, rotation procedure).

### Neutral

- The auth-helper service becomes a hot-path dependency. Its
  availability is part of the fleet's availability story (see SECURITY.md
  T3 and RUNBOOK).

## Alternatives considered

### Option A — Classic PAT with `admin:org`

Works in 30 minutes of setup. Fails on every other axis: the scope is
huge, it's tied to one user, rotation is manual, and the credential lives
on the host as a long-lived static value. Acceptable for a personal
experiment, not for a fleet that's supposed to be production-grade.

### Option B — Fine-grained PAT with org-runner write

Better than classic, but still user-bound: when the issuing user is
removed from the org, the token dies. Rotation is still manual.

### Option C — Per-runner OAuth device flow

Each runner does an OAuth device flow on boot. Doesn't fit the ephemeral
model: device-flow tokens expire too quickly to cover even one job, and
re-flow on every job is operator-hostile.

## References

- GitHub App auth flow:
  <https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/about-authentication-with-a-github-app>
- Registering self-hosted runners with App tokens:
  <https://docs.github.com/en/actions/hosting-your-own-runners/managing-self-hosted-runners-with-a-github-app>
- ADR-0002 (ephemeral runners).
- SECURITY.md (T2, T3 — key handling and helper compromise).
