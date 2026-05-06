#!/usr/bin/env bash
# Force-clean a stuck runner: remove the GitHub registration AND
# destroy the LXD container. Used by:
#   - Operators when a runner shows offline on GitHub but the LXC is
#     gone (orphan), or the runner is wedged and a systemd restart
#     inside the LXC won't recover it, or you're rebuilding from
#     scratch and want a guaranteed clean slate.
#   - The Phase 8b autoscaler, which calls this script during
#     scale-down events.
#
# Idempotent: missing LXC or missing GitHub registration is treated as
# already-clean, not an error. Exit code reflects success/failure;
# the autoscaler reads the exit code to label its
# ci_fleet_autoscaler_runner_deletions_total metric.
#
# Headless contract (Phase 8b refactor):
#   - No interactive prompts. Reads no stdin.
#   - Logs go to stdout/stderr in plain text; the autoscaler captures
#     them for the in-memory error trail.
#   - Exit codes:
#       0  success (or already-clean)
#       1  refusing to act (bad runner name)
#       2  missing required tool (gh / lxc / jq)
#       3  GitHub deregistration failed (LXC may still exist)
#       4  LXD delete failed
#       5  host-state cleanup failed
#
# Usage:
#   ./scripts/nuke-runner.sh runner-light-05
#
# Requirements:
#   - `gh` CLI authenticated against the org (admin:org scope).
#     The autoscaler invokes via its dedicated user; that user's
#     GH_TOKEN / gh auth must be pre-configured.
#   - `lxc` available to the operator (or sudo'd from the autoscaler).
#   - `jq`.

set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "Usage: $0 <runner-name>" >&2
    exit 1
fi

runner="$1"
ORG="${CI_FLEET_ORG:-bmckenziedev}"

case "$runner" in
    runner-*|ci-light-*|ci-heavy-*) ;;
    *)
        echo "refusing: '$runner' doesn't look like a runner name" >&2
        echo "(expected runner-*, ci-light-*, or ci-heavy-*)" >&2
        exit 1
        ;;
esac

need() {
    command -v "$1" >/dev/null 2>&1 || {
        echo "missing required tool: $1" >&2
        exit 2
    }
}
need gh
need lxc
need jq

echo "== nuke runner: ${runner} =="

# 1. Look up the runner ID on GitHub. A 404 / empty result means there's
#    no registration to remove — skip without complaint.
echo "-- step 1: GitHub registration --"
runner_id="$(gh api --paginate "/orgs/${ORG}/actions/runners" \
    | jq -r --arg name "$runner" \
      '.runners[]? | select(.name == $name) | .id' \
    | head -n1 || true)"

if [[ -n "$runner_id" ]]; then
    echo "removing runner id=${runner_id} from org ${ORG}"
    if ! gh api --method DELETE "/orgs/${ORG}/actions/runners/${runner_id}"; then
        echo "ERROR: GitHub deregistration failed for ${runner}" >&2
        exit 3
    fi
    echo "ok: GitHub registration removed"
else
    echo "ok: no GitHub registration found (already clean)"
fi

# 2. Destroy the LXC. --force handles "running" and "stopped" alike.
echo "-- step 2: LXC container --"
if lxc info "$runner" >/dev/null 2>&1; then
    if ! lxc delete --force "$runner"; then
        echo "ERROR: lxc delete failed for ${runner}" >&2
        exit 4
    fi
    echo "ok: LXC ${runner} destroyed"
else
    echo "ok: no LXC ${runner} found (already clean)"
fi

# 3. Host-side state. The role drops a per-runner directory under
#    /var/lib/ci-fleet/runners/; clean it so a re-deploy starts from
#    nothing. The autoscaler's sudoers wrap allows this without an
#    interactive password.
state_dir="/var/lib/ci-fleet/runners/${runner}"
echo "-- step 3: host state --"
if [[ -d "$state_dir" ]]; then
    if ! rm -rf -- "$state_dir"; then
        echo "ERROR: failed to remove ${state_dir}" >&2
        exit 5
    fi
    echo "ok: removed ${state_dir}"
else
    echo "ok: no host state at ${state_dir} (already clean)"
fi

echo
echo "${runner} fully nuked."
exit 0
