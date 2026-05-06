# auth-helper

Tiny FastAPI service that holds the ci-fleet GitHub App's private key
and mints runner registration tokens. Runs in its own LXD container;
only reachable from the CI bridge (`lxdbr-ci`).

See [ADR-0005](../docs/decisions/0005-github-app-over-pat.md) for the
rationale and [docs/diagrams/auth-flow.md](../docs/diagrams/auth-flow.md)
for the sequence.

## Endpoints

### `GET /healthz`

```json
{ "status": "ok", "app_id": "<APP_ID>", "installation_valid": true }
```

`installation_valid` flips to `true` once the helper has successfully
exchanged a JWT for an installation token at least once. Until then
(e.g. immediately after start) it is `false`. A `false` value after
traffic should be investigated — it indicates a key or permissions
problem.

### `POST /registration-token`

Body (optional):

```json
{ "runner_group": "default" }
```

Response:

```json
{
  "token": "<60s registration token>",
  "expires_at": "2026-04-27T12:00:00+00:00"
}
```

`runner_group` is accepted but currently ignored: GitHub Actions
registration tokens are org-scoped, not group-scoped — the runner picks
its group at `./config.sh` time via `--runnergroup`. The field is kept
on the request for forward compatibility (and so callers don't have to
change if we ever bind a token to a group).

## Auth chain

1. Sign a JWT (≤ 10-minute exp, RS256) with the App private key.
2. `POST /app/installations/{installation_id}/access_tokens` with the
   JWT bearer → installation token (≤ 1 h TTL).
3. `POST /orgs/{org}/actions/runners/registration-token` →
   registration token (60 s TTL).

The installation token is cached in process memory until ~5 minutes
before its expiry; concurrent refresh attempts are serialised by an
asyncio lock so a burst of runner starts produces a single
`/access_tokens` call.

## Configuration

Environment variables (set by the systemd unit on the host; injected
into the container at deploy time):

| Var                | Required | Default                | Description                                  |
|--------------------|----------|------------------------|----------------------------------------------|
| `APP_ID`           | yes      | —                      | Numeric GitHub App ID.                       |
| `INSTALLATION_ID`  | yes      | —                      | Numeric installation ID for the org.         |
| `ORG_NAME`         | yes      | —                      | Org slug (e.g., `<ORG_NAME>`).               |
| `PRIVATE_KEY_PATH` | no       | `/app/keys/gh-app.pem` | Path to the App `.pem` inside the container. |
| `LISTEN_ADDR`      | no       | `0.0.0.0`              | Bind address.                                |
| `LISTEN_PORT`      | no       | `8080`                 | Bind port.                                   |

The private key is mounted into the container read-only by the
`github_app_auth` Ansible role; the helper only reads it.

## Local dev

```bash
cd auth-helper
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
ruff check .
pytest
```

Tests run with no network access; the GitHub API is mocked with
[respx](https://lundberg.github.io/respx/).

## Container

```bash
docker build -t ci-fleet/auth-helper:dev .
docker run --rm \
  -e APP_ID=<APP_ID> \
  -e INSTALLATION_ID=<INSTALLATION_ID> \
  -e ORG_NAME=<ORG_NAME> \
  -v /etc/ci-fleet/gh-app.pem:/app/keys/gh-app.pem:ro \
  -p 8080:8080 \
  ci-fleet/auth-helper:dev
```

In production the image is built and run inside a dedicated LXD
container by the `github_app_auth` Ansible role; the host never runs
the helper directly.
