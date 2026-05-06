# ci-fleet-autoscaler

Pool-with-watermarks autoscaler for the ci-fleet light runner class
(Phase 8b). Runs as a host-level systemd service on `app-1`,
reads `ci_fleet_runner_*` from `github-runner-exporter` at
`10.50.0.6:9200/metrics`, and shells out to `ansible-playbook` (for
scale-up) or `scripts/nuke-runner.sh` (for scale-down) to mutate the
fleet.

This service runs **on the host**, not inside an LXC; it is the only
ci-fleet component authorised to mutate substrate state. See
[`docs/decisions/0025-autoscaler-on-host.md`](../docs/decisions/0025-autoscaler-on-host.md).

## What it autoscales

- `tenants.ci.runners` of profile `ci-light`, dynamic slots
  `runner-light-05` … `runner-light-99`.
- The static range `runner-light-01..04` is **never** scaled down.
- Heavy runners and the bots tenant are explicitly out of scope (see
  ADR-0024).

## Watermark model

| Knob                          | Default | Effect |
|-------------------------------|---------|--------|
| `min_light`                   | `2`     | Floor; scale-down stops here. |
| `max_light`                   | `8`     | Ceiling; scale-up stops here. |
| `scale_up_idle_threshold`     | `1`     | Scale up when `idle < 1` … |
| `scale_up_for`                | `60`    | … sustained this many seconds. |
| `scale_down_idle_threshold`   | `3`     | Scale down when `idle > 3` … |
| `scale_down_for`              | `600`   | … sustained this many seconds. |

Asymmetric `scale_up_for` (60s) vs `scale_down_for` (600s) damps
flapping; ADR-0022 has the rationale.

## Endpoints

- `GET /healthz` — `{"status": "ok"}` if the signal source is fresh
  and the loop isn't stuck mid-scale; `503` otherwise.
- `GET /metrics` — Prometheus exposition of `ci_fleet_autoscaler_*`.

The service binds `:9303` on the host. Reachable from app-1 only;
the Prometheus handoff entry in `file_sd_targets.json` points at
`localhost:9303`.

## State

`/var/lib/ci-fleet/autoscaler/state.json`. Atomic write via
`.tmp` + `rename`. Reloaded on restart so a service bounce does
not immediately re-scale.

## Subprocess invocation contract

When the autoscaler shells out to `ansible-playbook` (scale-up and
the post-event prometheus-targets refresh) it has to bridge three
gaps that an interactive operator never hits:

- **`cwd=/opt/ci-fleet`** — `ansible.cfg` uses `roles_path = roles`,
  a relative path. Without `cwd` set the role lookup fails.
- **`ANSIBLE_LOCAL_TEMP=/var/tmp/ci-fleet-autoscaler-ansible`** —
  the service user has no writable HOME and the post-sudo target
  (`/root/.ansible/tmp`) sits under `ProtectSystem=strict`, so the
  default scratch path errors with `[Errno 30] Read-only file
  system`. We pre-create `/var/tmp/ci-fleet-autoscaler-ansible` in
  the role at 0700 owned by the service user and `env_keep` the
  variable in `sudoers.d/ci-fleet-autoscaler` so the value reaches
  the elevated `ansible-playbook` invocation intact.
- **`--vault-password-file /etc/ci-fleet/vault-pass`** — the
  `ANSIBLE_VAULT_PASSWORD_FILE` env var likewise doesn't reliably
  cross the sudo hop, and `ansible.cfg`'s `vault_password_file =
  ~/.config/ci-fleet/vault-pass` resolves to a non-existent home
  for the service user. The CLI flag is placed **after** the
  playbook path so it matches the `playbook *` glob in
  `sudoers.d/ci-fleet-autoscaler` (CIFLEET_AS_CREATE).

`scripts/nuke-runner.sh` (scale-down) is plain shell — no ansible
plumbing — and runs without the cwd/env overrides.

## Dev

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest
```

The autoscaler's decision logic and state persistence are unit-
tested in isolation (no LXD, no Ansible, no GitHub).
End-to-end verification is the
`.github/workflows/autoscaler-verify.yml` workflow.
