"""Subprocess invocations that mutate the fleet.

Scale-up: ``ansible-playbook autoscaler-create-runner.yml`` with the
single-runner override variables. The same ``github_runner`` role
that the static fleet uses; the role accepts the runner name /
profile / labels via vars and is already idempotent. ADR-0025
explains why the autoscaler is allowed to invoke ansible-playbook
directly on the host.

Scale-down: ``scripts/nuke-runner.sh`` (refactored for headless
invocation). The script removes the GitHub registration and destroys
the LXD container; it is idempotent on missing runners.

After every successful scale event the autoscaler re-applies
``observability.yml --tags prometheus-targets`` so the monitoring
team's ``file_sd_targets.json`` picks up the new runner endpoints
within Prometheus's ~30s file_sd refresh.

All subprocesses are invoked synchronously via ``asyncio.to_thread``
so the FastAPI metrics loop continues to update gauges while a
multi-minute ansible apply is in progress.
"""

from __future__ import annotations

import asyncio
import os
import subprocess  # noqa: S404
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ActionResult:
    ok: bool
    rc: int
    stdout: str
    stderr: str


@dataclass
class ActionRunnerConfig:
    """Where the autoscaler finds the artefacts it shells out to.

    All paths are absolute on the host. Defaults match the role's
    install layout (``ci_fleet_repo_dir`` ends up at
    ``/opt/ci-fleet`` after the autoscaler role's "Sync repo to host"
    task; tests override).
    """

    repo_dir: Path = Path("/opt/ci-fleet")
    inventory_dir: Path = Path("/opt/ci-fleet/ansible/inventory/production")
    ansible_playbook_bin: str = "/usr/bin/ansible-playbook"
    nuke_runner_script: Path = Path("/opt/ci-fleet/scripts/nuke-runner.sh")
    sudo_bin: str = "/usr/bin/sudo"
    # ansible.cfg's roles_path is relative to cwd; we cd into repo_dir
    # before exec so it resolves. ansible_local_temp is the writable
    # tmp dir handed in via env (the service user can't write to
    # repo_dir/.ansible/tmp). vault_password_file is passed on the
    # CLI — env_keep through sudo is unreliable, and the path must
    # land *after* the playbook arg so the sudoers `*` glob matches
    # it (see CIFLEET_AS_CREATE).
    vault_password_file: Path = Path("/etc/ci-fleet/vault-pass")
    # /var/tmp survives reboots, isn't covered by ProtectSystem=strict,
    # and (unlike $HOME) is writable for system users. The autoscaler
    # role pre-creates this path at 0700 owned by the service user;
    # sudoers env_keep then carries the value across to root so the
    # ansible-playbook subprocess writes scratch files here instead of
    # the read-only /root/.ansible/tmp default.
    ansible_local_temp: str = "/var/lib/ci-fleet/autoscaler/ansible-home"  # noqa: S108
    # Profile + labels for newly created light runners. Match the
    # static-range entries in tenants.ci.runners.
    runner_profile: str = "ci-light"
    runner_labels: str = "self-hosted,linux,app1,light"
    # Subprocess timeouts (seconds). Generous to allow first-deploy
    # apt installs inside a fresh LXC; the loop's "stuck mid-scale"
    # alert fires at 5 minutes, so anything over that flips healthz
    # red regardless.
    create_timeout: int = 600
    delete_timeout: int = 180
    targets_refresh_timeout: int = 120

    @property
    def autoscaler_create_playbook(self) -> Path:
        return self.repo_dir / "ansible/playbooks/autoscaler-create-runner.yml"

    @property
    def observability_playbook(self) -> Path:
        return self.repo_dir / "ansible/playbooks/observability.yml"


class FleetActions:
    """High-level scale-up / scale-down operations.

    Bound to a config so tests can substitute paths. The class is
    deliberately thin — most behaviour is in the Ansible role and
    the nuke-runner script — but it gives the loop one place to
    enforce timeouts and capture stdout/stderr for the metrics labels.
    """

    def __init__(self, config: ActionRunnerConfig) -> None:
        self._config = config

    async def create_runner(self, runner_name: str) -> ActionResult:
        """Run the autoscaler-create-runner.yml playbook against app-1
        with overrides for the named runner. The playbook is a
        single-task wrapper around the github_runner role; passing the
        name + profile + labels in via -e ensures the role acts on
        only this runner.
        """
        cmd = [
            self._config.sudo_bin,
            "-n",
            self._config.ansible_playbook_bin,
            "-i",
            str(self._config.inventory_dir),
            str(self._config.autoscaler_create_playbook),
            "--vault-password-file",
            str(self._config.vault_password_file),
            "-e",
            f"autoscaler_runner_name={runner_name}",
            "-e",
            f"autoscaler_runner_profile={self._config.runner_profile}",
            "-e",
            f"autoscaler_runner_labels={self._config.runner_labels}",
        ]
        return await _run(
            cmd,
            timeout=self._config.create_timeout,
            cwd=self._config.repo_dir,
            extra_env=self._ansible_env(),
        )

    async def delete_runner(self, runner_name: str) -> ActionResult:
        """Headless invocation of nuke-runner.sh. The script is
        idempotent on missing runners and exits 0 even if the GitHub
        registration is already gone.
        """
        cmd = [
            self._config.sudo_bin,
            "-n",
            str(self._config.nuke_runner_script),
            runner_name,
        ]
        return await _run(cmd, timeout=self._config.delete_timeout)

    async def refresh_prometheus_targets(self) -> ActionResult:
        """Re-render docs/observability/file_sd_targets.json after a
        scale event. Same playbook --tags surface that the RUNBOOK
        documents for manual fleet edits (post-Phase-7).
        """
        cmd = [
            self._config.sudo_bin,
            "-n",
            self._config.ansible_playbook_bin,
            "-i",
            str(self._config.inventory_dir),
            str(self._config.observability_playbook),
            "--tags",
            "prometheus-targets",
            "--vault-password-file",
            str(self._config.vault_password_file),
        ]
        return await _run(
            cmd,
            timeout=self._config.targets_refresh_timeout,
            cwd=self._config.repo_dir,
            extra_env=self._ansible_env(),
        )

    def _ansible_env(self) -> dict[str, str]:
        """Env additions that must reach ansible-playbook. Service
        user has no writable HOME, so ANSIBLE_LOCAL_TEMP redirects
        the per-run scratch dir into /tmp where the user *can* write.
        """
        return {
            "ANSIBLE_LOCAL_TEMP": self._config.ansible_local_temp,
            "ANSIBLE_HOME": self._config.ansible_local_temp,
            # sudo resets HOME to the target user's home (/root) by default,
            # which causes ansible to attempt /root/.ansible/tmp under
            # ProtectSystem=strict. Override via env_keep + explicit set so
            # the subprocess's HOME points at our writable scratch dir.
            "HOME": self._config.ansible_local_temp,
        }


async def _run(
    cmd: list[str],
    timeout: int,
    cwd: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> ActionResult:
    def _execute() -> ActionResult:
        env = {
            **os.environ,
            # Ansible logs go straight to journald via the service
            # unit; turn off cowsay and force colour-off for legible
            # structured logs.
            "ANSIBLE_NOCOWS": "1",
            "ANSIBLE_FORCE_COLOR": "0",
        }
        if extra_env:
            env.update(extra_env)
        try:
            proc = subprocess.run(  # noqa: S603
                cmd,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=str(cwd) if cwd is not None else None,
                env=env,
            )
            return ActionResult(
                ok=proc.returncode == 0,
                rc=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
            )
        except subprocess.TimeoutExpired as exc:
            return ActionResult(
                ok=False,
                rc=124,  # GNU timeout(1) convention
                stdout=exc.stdout or "",
                stderr=(exc.stderr or "") + f"\n[autoscaler] timed out after {timeout}s",
            )
        except FileNotFoundError as exc:
            return ActionResult(ok=False, rc=127, stdout="", stderr=str(exc))

    return await asyncio.to_thread(_execute)
