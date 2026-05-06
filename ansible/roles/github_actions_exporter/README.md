# `github_actions_exporter`

Deploys the `github-runner-exporter` service into its own LXD
container on `lxdbr-ci`. The service polls GitHub's organization
runners API every 30 seconds and exposes `ci_fleet_runner_*`
Prometheus metrics for the monitoring stack to scrape.

Source code lives at `/github-runner-exporter/` (parallel to
`/auth-helper/`); this role builds the Docker image inside the LXC
and runs it.

## Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `runner_exporter_container` | `github-runner-exporter` | LXC name. |
| `runner_exporter_listen_port` | `{{ runner_exporter_port }}` (9200) | TCP port the exporter binds inside the LXC. |
| `runner_exporter_poll_interval_seconds` | `30` | GitHub API poll cadence. |
| `runner_exporter_app_id` | `{{ github_app_id }}` | GitHub App id (vault). |
| `runner_exporter_installation_id` | `{{ github_installation_id }}` | Installation id (vault). |
| `runner_exporter_org_name` | `{{ github_org_name }}` | Org slug (vault). |

## Dependencies

None at the role level. The LXC profile (substrate) and the host's
`/etc/ci-fleet/gh-app.pem` (operator-placed) are prerequisites; the
role validates both and fails fast if either is missing.

## Why a separate role / LXC

The plan locked separation of concerns: a bug in token issuance
(auth-helper) should not take runner-state visibility down with it.
See ADR-0019.
