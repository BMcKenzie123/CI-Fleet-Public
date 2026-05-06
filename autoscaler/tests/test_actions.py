"""Subprocess invocation contract for FleetActions.

The autoscaler runs as a non-root systemd user with no writable HOME
and reaches ansible-playbook via sudo. Three things have to be true
for the playbook to actually decrypt vault and write its scratch
files: cwd must be the repo (so ansible.cfg's relative roles_path
resolves), ANSIBLE_LOCAL_TEMP must point at a service-writable dir,
and --vault-password-file must be on the CLI *after* the playbook
path so the sudoers `*` glob accepts it. These tests pin all three.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from autoscaler.actions import ActionRunnerConfig, FleetActions


class _CompletedProcessStub:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


@pytest.fixture
def config(tmp_path: Path) -> ActionRunnerConfig:
    repo = tmp_path / "repo"
    return ActionRunnerConfig(
        repo_dir=repo,
        inventory_dir=repo / "ansible/inventory/production",
        nuke_runner_script=repo / "scripts/nuke-runner.sh",
        vault_password_file=Path("/etc/ci-fleet/vault-pass"),
        ansible_local_temp="/var/tmp/ci-fleet-autoscaler-ansible",  # noqa: S108
    )


async def test_create_runner_sets_cwd_and_local_temp(config: ActionRunnerConfig) -> None:
    actions = FleetActions(config)

    with patch("autoscaler.actions.subprocess.run") as run:
        run.return_value = _CompletedProcessStub()
        await actions.create_runner("runner-light-05")

    kwargs = run.call_args.kwargs
    assert kwargs["cwd"] == str(config.repo_dir)
    assert kwargs["env"]["ANSIBLE_LOCAL_TEMP"] == config.ansible_local_temp
    # Other ansible env still applied.
    assert kwargs["env"]["ANSIBLE_NOCOWS"] == "1"
    assert kwargs["env"]["ANSIBLE_FORCE_COLOR"] == "0"


async def test_create_runner_passes_vault_flag_after_playbook(
    config: ActionRunnerConfig,
) -> None:
    """Sudoers CIFLEET_AS_CREATE matches `... playbook *`. The vault
    flag has to land *after* the playbook path or the sudo call is
    rejected.
    """
    actions = FleetActions(config)

    with patch("autoscaler.actions.subprocess.run") as run:
        run.return_value = _CompletedProcessStub()
        await actions.create_runner("runner-light-05")

    cmd = run.call_args.args[0]
    playbook = str(config.autoscaler_create_playbook)
    assert playbook in cmd
    flag_idx = cmd.index("--vault-password-file")
    assert flag_idx > cmd.index(playbook)
    assert cmd[flag_idx + 1] == str(config.vault_password_file)


async def test_refresh_targets_sets_cwd_local_temp_and_vault_flag(
    config: ActionRunnerConfig,
) -> None:
    actions = FleetActions(config)

    with patch("autoscaler.actions.subprocess.run") as run:
        run.return_value = _CompletedProcessStub()
        await actions.refresh_prometheus_targets()

    kwargs = run.call_args.kwargs
    assert kwargs["cwd"] == str(config.repo_dir)
    assert kwargs["env"]["ANSIBLE_LOCAL_TEMP"] == config.ansible_local_temp

    cmd = run.call_args.args[0]
    playbook = str(config.observability_playbook)
    assert "--vault-password-file" in cmd
    assert cmd.index("--vault-password-file") > cmd.index(playbook)
    assert cmd[cmd.index("--vault-password-file") + 1] == str(
        config.vault_password_file
    )


async def test_delete_runner_does_not_apply_ansible_env(
    config: ActionRunnerConfig,
) -> None:
    """nuke-runner.sh is a plain shell script (lxc + systemctl + gh).
    No ansible plumbing needed; no cwd/extra-env override applied so
    the script keeps running in the inherited cwd.
    """
    actions = FleetActions(config)

    with patch("autoscaler.actions.subprocess.run") as run:
        run.return_value = _CompletedProcessStub()
        await actions.delete_runner("runner-light-05")

    kwargs = run.call_args.kwargs
    assert kwargs["cwd"] is None
    assert "ANSIBLE_LOCAL_TEMP" not in kwargs["env"]
