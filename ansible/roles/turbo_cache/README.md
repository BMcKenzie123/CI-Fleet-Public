# `turbo_cache`

Deploys an nginx HTTP caching proxy in front of npm, PyPI, and the
Docker Hub registry. One LXC, three virtual hosts (one per upstream
registry), each with its own `proxy_cache` zone backed by a host
bind-mount so cache contents survive container restarts.

The cache is the production move toward eliminating cold per-runner
package fetches, which in Phase 5 hit external registries on every
job. See [ADR-0017](../../../docs/decisions/0017-turbo-cache-nginx-vs-specialized.md)
for the choice of nginx-with-multiple-vhosts over specialized
per-registry tools (devpi/Verdaccio/Nexus) and
[ADR-0018](../../../docs/decisions/0018-cache-discovery-via-runner-env.md)
for the runner-env-var discovery model.

## What it deploys

- An LXC named `turbo-cache` consuming the substrate-declared
  `turbo-cache` profile (static IP `10.50.0.20` on `lxdbr-ci`,
  `cache_storage` bind-mount from `/var/lib/ci-fleet/turbo-cache`).
- Three nginx vhosts inside the LXC:
  | Port | Upstream                    | Zone     | Default size |
  |------|-----------------------------|----------|--------------|
  | 3001 | `registry.npmjs.org`        | `npm`    | 10 GB        |
  | 3002 | `pypi.org`                  | `pypi`   | 10 GB        |
  | 3003 | `registry-1.docker.io`      | `docker` | 20 GB        |
- A `/_health` endpoint on each vhost — used by the role's smoke test
  and the `turbo-cache-verify.yml` workflow.
- Per-vhost access + error logs under `/var/log/nginx/{npm,pypi,docker}.{access,error}.log`.

Cache contents are not authoritative — losing this LXC slows builds
but never breaks them, because runners' tooling falls through to the
upstream registries when the cache is unreachable (see ADR-0018,
"Failure semantics").

## Variables

| Variable                          | Default                       | Description                                      |
|-----------------------------------|-------------------------------|--------------------------------------------------|
| `turbo_cache_container`           | `turbo-cache`                 | LXC name.                                        |
| `turbo_cache_listen_address`      | `{{ turbo_cache_ip }}`        | Bind address (10.50.0.20 from substrate).        |
| `turbo_cache_npm_listen_port`     | `{{ turbo_cache_npm_port }}`  | Listen port for the npm vhost.                   |
| `turbo_cache_pypi_listen_port`    | `{{ turbo_cache_pypi_port }}` | Listen port for the pypi vhost.                  |
| `turbo_cache_docker_listen_port`  | `{{ turbo_cache_docker_port }}` | Listen port for the docker registry vhost.     |
| `turbo_cache_npm_upstream`        | `https://registry.npmjs.org`  | Upstream registry for the npm vhost.             |
| `turbo_cache_pypi_upstream`       | `https://pypi.org`            | Upstream registry for the pypi vhost.            |
| `turbo_cache_docker_upstream`     | `https://registry-1.docker.io` | Upstream registry for the docker mirror vhost.  |
| `turbo_cache_npm_max_size`        | `10g`                         | proxy_cache max_size for the npm zone.           |
| `turbo_cache_pypi_max_size`       | `10g`                         | proxy_cache max_size for the pypi zone.          |
| `turbo_cache_docker_max_size`     | `20g`                         | proxy_cache max_size for the docker zone.        |
| `turbo_cache_inactive`            | `30d`                         | Inactive eviction window for all zones.          |
| `turbo_cache_valid`               | `30d`                         | proxy_cache_valid for 200 responses.             |
| `turbo_cache_profiles`            | `[default, turbo-cache]`      | Profile stack applied to the container.          |
| `turbo_cache_host_storage_dir`    | `/var/lib/ci-fleet/turbo-cache` | Host path bind-mounted as /var/cache/nginx.    |

## Dependencies

- Substrate (`ansible/playbooks/lxd-substrate.yml`) must have applied
  at least once since Phase 6 so the `turbo-cache` profile and the
  expanded `inet ci_fleet` allow rules (npm/pypi/docker ports) exist.
- The role does NOT depend on auth-helper. The cache speaks plain HTTP
  to its upstreams' public APIs only — no GitHub App credentials,
  no auth tokens.

## Failure semantics

- **Cold cache, first-pull is slow.** A miss reaches upstream over
  the host's NAT; the second runner that needs the same package gets
  the cached copy. Acceptable trade-off vs pre-population (ADR-0017).
- **Cache LXC down.** Runners tooling that uses the env-var-injected
  registry URL gets a connection-refused. npm and pip fail loudly;
  Docker pulls fall back to upstream because `registry-mirrors` is
  best-effort by design. The fleet keeps running but loses the
  cache benefit (ADR-0018).
- **Upstream registry down.** `proxy_cache_use_stale` keeps serving
  cached entries to runners; only first-time fetches of new packages
  fail.

## Verification

The role's last three tasks are health-checks against
`http://10.50.0.20:300{1,2,3}/_health` from the host. After apply:

```bash
# Validate the running rules let runners reach the cache:
sudo nft list table inet ci_fleet | grep -E '10\.50\.0\.20:(3001|3002|3003)'

# Smoke-test the vhosts from the host:
for port in 3001 3002 3003; do
  curl -sf http://10.50.0.20:$port/_health && echo " ($port ok)"
done

# Inspect cache hit/miss for a real request:
curl -sI http://10.50.0.20:3001/lodash | grep -i 'x-cache-status'
```

The `X-Cache-Status` header is the diagnostic — it returns `MISS`
on first pull, `HIT` on subsequent pulls, and `STALE` when nginx is
serving cached bytes because upstream is unreachable.

End-to-end verification including a runner-side `npm install` /
`pip install` lives in `.github/workflows/turbo-cache-verify.yml`.

## Status

Phase 6.
