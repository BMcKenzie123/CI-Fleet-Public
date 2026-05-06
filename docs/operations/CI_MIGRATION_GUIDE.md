# CI Migration Guide

This guide is for repo owners migrating CI workflows from GitHub-hosted runners to ci-fleet self-hosted runners. The migration is gradual, per-workflow, and reversible. Read [ADR-0027](../decisions/0027-runner-label-scheme.md) for the runner label scheme, [ADR-0028](../decisions/0028-gradual-cutover.md) for the cutover model, and [ADR-0029](../decisions/0029-fallback-path-requirement.md) for the rollback contract before migrating anything.

## Quickstart

For most workflows, migration is a one-line change:

```yaml
jobs:
  test:
    runs-on: [self-hosted, linux, light]
    steps:
      - uses: actions/checkout@v4
      - run: pnpm test
```

That's it. The job now runs on a ci-fleet light runner instead of `ubuntu-latest`. Replace `light` with `heavy` for slow or memory-hungry jobs. Always include `self-hosted` and `linux` as the first two labels — those are the standard GitHub-Actions identifiers, and ci-fleet runners advertise both.

The previous `runs-on:` value belongs in a comment immediately above for fast rollback (per ADR-0029):

```yaml
jobs:
  test:
    # Previous: runs-on: ubuntu-latest
    runs-on: [self-hosted, linux, light]
```

When in doubt, start light. If the job times out or OOMs, escalate to heavy.

## Light vs Heavy Classification

Light runners have 2 vCPU and 4GB RAM. Heavy runners have 4 vCPU and 8GB RAM. The classification is about expected resource use, not strict enforcement.

**Light** is for jobs that complete in under five minutes on a 2-CPU, 4GB-RAM runner: lint, format-check, unit tests, smoke tests, static analysis, doc generation, type-checking, dependency audits. Most CI workflows fall here.

**Heavy** is for jobs that exceed those bounds: Docker image builds, integration tests with multiple services, large compile jobs (Rust release builds, monolith TypeScript projects), end-to-end browser tests, anything you'd expect to take more than five minutes on the equivalent of a `ubuntu-latest` runner today.

The escalation path is one-directional and cheap. Migrate as light, run a few times, observe duration in the GitHub Actions UI. If it consistently runs over five minutes or hits OOMs, change `light` to `heavy` and merge a follow-up. There's no penalty for re-classifying.

## Common Patterns

### Matrix builds with mixed weight

A single workflow can have light and heavy jobs side by side. Each job picks its own runner:

```yaml
jobs:
  lint:
    runs-on: [self-hosted, linux, light]
    steps: [...]

  build-image:
    runs-on: [self-hosted, linux, heavy]
    steps: [...]

  unit-test:
    strategy:
      matrix:
        node: [18, 20, 22]
    runs-on: [self-hosted, linux, light]
    steps: [...]
```

The matrix expansion above produces three jobs, each landing on a light runner. If you need different weights per matrix entry, use a `runs-on:` expression:

```yaml
jobs:
  test:
    strategy:
      matrix:
        suite: [unit, integration]
    runs-on:
      - self-hosted
      - linux
      - ${{ matrix.suite == 'integration' && 'heavy' || 'light' }}
```

### Reusable workflows

Reusable workflows (`uses: ./.github/workflows/foo.yml`) inherit nothing about `runs-on:` from the caller. Set `runs-on:` inside the reusable workflow's job definitions:

```yaml
# .github/workflows/_test.yml (reusable)
on:
  workflow_call:
    inputs:
      weight:
        type: string
        default: light

jobs:
  test:
    runs-on: [self-hosted, linux, "${{ inputs.weight }}"]
    steps: [...]
```

### Conditional fallback to ubuntu-latest

If you want a workflow to fall back to GitHub-hosted automatically when a feature flag is off, use a repository variable plus a conditional `runs-on:`:

```yaml
jobs:
  test:
    runs-on: ${{ vars.USE_CI_FLEET == 'true' && fromJSON('["self-hosted", "linux", "light"]') || 'ubuntu-latest' }}
```

Set `USE_CI_FLEET` at the repo or org level. Toggle off to revert without code changes. This is heavier syntax than the rollback PR pattern in ADR-0029 but useful for org-wide flips.

## turbo-cache Integration

turbo-cache is a single nginx LXC at `10.50.0.20` that proxies and caches package and image registries on protocol-specific ports (per [ADR-0017](../decisions/0017-turbo-cache-nginx-vs-specialized.md)):

| Port | Upstream | Use |
|------|----------|-----|
| 3001 | registry.npmjs.org | npm / pnpm / yarn |
| 3002 | pypi.org | pip / poetry / uv |
| 3003 | registry-1.docker.io | docker pull / build |

Runners on `lxdbr-runners` (10.50.1.0/24) can reach `10.50.0.20` directly across the services bridge. Runners on the bot tenant cannot. Cross-tenant isolation is enforced at the nftables layer.

[ADR-0018](../decisions/0018-cache-discovery-via-runner-env.md) covers how cache discovery works at the runner level — the runner image bakes in environment variables and config files that point package managers at turbo-cache by default. **You usually don't need to do anything to use it.** The recipes below are for cases where your workflow's build step overrides the defaults.

### npm / pnpm / yarn

The runner image sets `npm_config_registry=http://10.50.0.20:3001` globally. If your workflow uses `actions/setup-node@v4` with a custom `registry-url`, the action will overwrite this. Either drop the override or point it at turbo-cache:

```yaml
- uses: actions/setup-node@v4
  with:
    node-version: 20
    registry-url: http://10.50.0.20:3001
```

For pnpm, the same `npm_config_registry` env var is honored. For yarn classic, set it via `YARN_NPM_REGISTRY_SERVER`.

### pip / poetry / uv

The runner image writes a `/etc/pip.conf` with `index-url = http://10.50.0.20:3002/simple/`. Most pip invocations honor this. If your workflow installs pip into a venv with `--no-cache-dir` or sets `PIP_INDEX_URL` explicitly, point it at turbo-cache:

```yaml
- run: |
    python -m venv .venv
    .venv/bin/pip install --index-url http://10.50.0.20:3002/simple/ -r requirements.txt
```

For poetry, set `POETRY_REPOSITORIES_PYPI_URL=http://10.50.0.20:3002/simple/` or configure a custom source in `pyproject.toml`.

### Docker

The runner image configures `/etc/docker/daemon.json` with `"registry-mirrors": ["http://10.50.0.20:3003"]`, which makes `docker pull` go through turbo-cache transparently for `docker.io` images. No workflow changes needed for the common case.

For BuildKit cache exports (sharing cache across runs), you can use the inline cache or a registry-backed cache pointed at turbo-cache:

```yaml
- uses: docker/build-push-action@v5
  with:
    context: .
    push: true
    tags: ${{ env.IMAGE_TAG }}
    cache-from: type=registry,ref=10.50.0.20:3003/myrepo/cache
    cache-to: type=registry,ref=10.50.0.20:3003/myrepo/cache,mode=max
```

Note that turbo-cache is a pull-through proxy; it does not host a registry for your own images. Use a separate registry for that.

## Network Access

ci-fleet runners can reach the public internet via NAT — `apt`, `npm install`, `git clone`, GitHub API calls, third-party API calls all work as they do on `ubuntu-latest`.

What runners **cannot** reach that GitHub-hosted runners technically could:

- `localhost:NNNN` services that the workflow expects to set up itself (databases, mock servers, etc.). On GitHub-hosted, your workflow brings up Postgres on `localhost:5432` and connects to it. On ci-fleet that still works the same way — the database runs inside the runner LXC. The thing that doesn't work is connecting to a database on the **operator's** localhost, which was never a real pattern but worth calling out.
- Services on the host's private network (10.0.0.0/24, the Hetzner vSwitch). ci-fleet runners are on `lxdbr-runners` (10.50.1.0/24) with NAT egress only. They cannot reach the production Postgres on 10.0.0.2, the production app's host port 3001, etc. This is intentional — it's the same isolation that prevents a compromised runner from reaching production.
- Other tenants. CI runners cannot reach the bot tenant on `lxdbr-bots` (10.50.2.0/24). This is also intentional.

What runners **can** reach that ubuntu-latest cannot:

- turbo-cache (10.50.0.20:3001-3003)
- auth-helper (10.50.0.5:8080) for GitHub App token retrieval, if your workflow needs it
- Other runners on `lxdbr-runners` (rare; usually you don't want this, but available)

DNS resolution inside runners goes through the bridge's dnsmasq for `*.lxd` names and forwards public DNS to the host's resolver. Public hostnames resolve normally; LXC-internal hostnames like `auth-helper.ci.lxd` resolve to their bridge IPs.

## Workspace Cleanup

Self-hosted runners persist between jobs. The same LXC handles many jobs over its lifetime. This means workspace state from a previous job can leak into the next one if you're not careful.

`actions/checkout@v4` defaults to `clean: true`, which removes untracked files before checkout. **Don't change this.** Setting `clean: false` is a foot-gun on self-hosted; you'll get spurious diffs, leftover build artifacts, and "works on GitHub-hosted, fails on ci-fleet" surprises.

Other state to be mindful of:

- `/tmp` is shared across jobs within the same LXC's lifetime. If your job writes secrets, build artifacts, or large temp files there, clean them at the end of the job.
- Globally-installed packages (`apt install`, `npm install -g`) persist. Don't install build tools globally in CI; use the project's package manager and lockfile.
- Environment variables in `/etc/environment` or shell rc files persist. Don't write to those from a workflow step.
- Docker images and volumes persist between jobs. If your workflow builds many images and you're worried about disk, prune at the end of the job: `docker system prune -af --filter "until=1h"`.

The runner image is rebuilt periodically, which clears all of this automatically. But within a single image's lifetime, treat the workspace as if you might be sharing it with another job five minutes later — because you are.

## Secrets Handling

Secrets behave the same on ci-fleet runners as they do on `ubuntu-latest`:

- `GITHUB_TOKEN` is injected per-job by the Actions runtime; same scope, same lifetime, same usage.
- Repository and organization secrets accessed via `${{ secrets.FOO }}` work identically.
- `repository_dispatch` and `workflow_dispatch` event payloads are delivered the same way.

What's different:

- ci-fleet's own internal Ansible state — vault.yml, the GitHub App private key, infrastructure secrets — is **not** accessible from CI workflows. That's a separate trust boundary, locked in by the autoscaler's restricted sudoers (per [ADR-0025](../decisions/0025-autoscaler-on-host.md)). Workflows you migrate from your repos cannot read ci-fleet's vault.
- If your workflow needs to authenticate to GitHub as the ci-fleet GitHub App (e.g., to dispatch workflows in another repo), use the auth-helper sidecar at `http://auth-helper.ci.lxd:8080` rather than baking the App private key into the workflow.

There is no secrets cleanup concern between jobs. Each job gets a fresh environment with fresh secret injection; the runtime handles redaction in logs.

## Troubleshooting

### "My job is queued forever"

Three possible causes, in order of likelihood:

1. **All matching runners are busy.** Check `ci_fleet_runner_busy` and `ci_fleet_runner_online` from the runner exporter:

   ```sh
   curl -s http://10.50.0.6:9200/metrics | grep -E 'ci_fleet_runner_(busy|online)'
   ```

   If `online == busy`, the fleet is saturated. Wait for jobs to drain or trigger autoscale (see below).

2. **Autoscaler is down or stuck.** Check the autoscaler's own health:

   ```sh
   curl -s http://127.0.0.1:9303/healthz
   ```

   Should return `{"status":"ok",...}`. If it returns 503 or refuses connections, the autoscaler is down or stuck. See `RUNBOOK.md` autoscaler operations section.

3. **Your `runs-on:` labels don't match any runner.** This produces the same symptom (queued forever) as a saturated fleet. Verify your labels are exactly `[self-hosted, linux, light]` or `[self-hosted, linux, heavy]`. Other label combinations won't match.

### "Job failed where it passed on GH-hosted"

Most common cause is workspace cleanup leakage — see the workspace cleanup section above. Run the failing job twice in a row on the same runner and see if the second run reproduces the failure even after `git checkout` succeeded; that's the signal.

Second most common cause is network access — your workflow expected to reach a host on the operator's private network or on the public internet via a path that's blocked. See the network access section above.

Third: Docker-related, especially around BuildKit cache. If your workflow does `docker buildx build` with cache flags, the cache backend may behave differently between hosts. Try without the cache to isolate.

### "How do I see what the runner is actually doing?"

SSH to app-1, then enter the runner LXC:

```sh
sudo lxc exec runner-light-NN -- bash
# Inside the runner LXC:
sudo journalctl -u 'actions.runner.*' --since "5 minutes ago" --no-pager | tail -100
```

The runner's stdout/stderr is in the journal. Workflow step output is also visible in the GitHub Actions UI but the runner-side journal sometimes catches things the UI swallows.

### "How do I verify the autoscaler is firing?"

Check the decisions counter trend:

```sh
curl -s http://127.0.0.1:9303/metrics | grep -E '^ci_fleet_autoscaler_(decisions_total|runner_creations_total|runner_deletions_total)'
```

Then watch the autoscaler journal during a load event:

```sh
sudo journalctl -u ci-fleet-autoscaler -f --no-pager | grep '"action"'
```

Each line is one decision. `"action": "no_change"` is steady state. `"action": "scale_up"` or `"scale_down"` means the autoscaler decided to act; `runner_creations_total` and `runner_deletions_total` should increment shortly after.

## Rollback Procedure

Per ADR-0029, every migrated workflow keeps its previous `runs-on:` value in a comment. Rollback is a one-line PR:

```yaml
jobs:
  test:
    # Previous: runs-on: ubuntu-latest
    runs-on: ubuntu-latest  # was: [self-hosted, linux, light]
```

When to use temporary disable vs permanent revert:

- **Temporary disable** (revert one workflow on one repo): the fleet is having an issue affecting that workflow specifically (e.g., your workflow needs Docker BuildKit and there's a known turbo-cache bug). Open a 1-line PR, merge fast, file an issue against ci-fleet to track the underlying problem. Re-migrate when fixed.
- **Permanent revert** (this workflow stays on `ubuntu-latest` forever): the workflow has a hard incompatibility with self-hosted that we don't intend to fix. Common cases: macOS-only builds, Windows-only builds, jobs that need GitHub-hosted runner-specific tooling (e.g., the `actions-runner-controller` operator's webhook tests). Document the reason in the comment.

For ci-fleet itself, the bootstrap and smoke workflows (`runner-smoke-light.yml`, `runner-smoke-heavy.yml`) **stay on ubuntu-latest permanently** — see ADR-0029. If ci-fleet's substrate breaks, those workflows are the only path to running CI for the fix; routing them through the broken substrate would deadlock recovery.

## Migration Progress Tracker

This table tracks per-workflow migration status across known bmckenziedev repos. Update it as PRs land. Status values: `planned` (not yet started), `in-progress` (PR open or branch testing), `migrated` (merged, running on ci-fleet), `held` (intentionally on ubuntu-latest), `blocked` (started but reverted; needs investigation).

| Repo | Workflow | Status | Light/Heavy | GH-hosted baseline (p95) | ci-fleet (p95) | Notes |
|------|----------|--------|-------------|--------------------------|----------------|-------|
| ci-fleet | adr-check.yml | planned | light | — | — | |
| ci-fleet | autoscaler-verify.yml | planned | light | — | — | |
| ci-fleet | lint.yml | migrated | light | — | — | |
| ci-fleet | molecule.yml | planned | heavy | — | — | LXC tests |
| ci-fleet | network-isolation-verify.yml | planned | light | — | — | |
| ci-fleet | observability-verify.yml | planned | light | — | — | |
| ci-fleet | runner-fleet-stress.yml | planned | heavy | — | — | |
| ci-fleet | runner-smoke-heavy.yml | held | — | — | — | Stays on ubuntu-latest per ADR-0029 (bootstrap path) |
| ci-fleet | runner-smoke-light.yml | held | — | — | — | Stays on ubuntu-latest per ADR-0029 (bootstrap path) |
| ci-fleet | secret-scan.yml | planned | light | — | — | |
| ci-fleet | turbo-cache-verify.yml | planned | light | — | — | |
| tradeup.tf | (TBD) | planned | — | — | — | Audit workflows during 9.1 |
| checkpaint.tf | (TBD) | planned | — | — | — | Audit workflows during 9.2 |
| bedrock.tf | (TBD) | planned | — | — | — | Audit workflows during 9.3 |
| autobot-fork-of-fork | (TBD) | planned | — | — | — | Pending repo creation |
| trading-analysis | — | skipped | — | — | — | Repo deprecated |

Update durations after at least 10 post-migration runs are observed; record the p95 from the GitHub Actions UI. Significant regressions (50%+ slower) should be investigated and noted in the Notes column before being accepted as the new baseline.
