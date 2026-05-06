#!/usr/bin/env bash
# One-time Phase 5 helper: nuke and recreate every runner so the
# fleet ends up on lxdbr-runners.
#
# Why: substrate apply changes the parent bridge on the ci-light /
# ci-heavy profiles, but LXD does not migrate the network of an
# already-running container when the parent profile changes. Existing
# runner LXCs stay on lxdbr-ci until they are destroyed. The runner
# fleet is designed to be ephemeral, so the cheapest path back to a
# fully-on-lxdbr-runners fleet is to recycle each runner.
#
# What this script does, in order:
#   1. For each entry in runners.yml, call scripts/nuke-runner.sh
#      (de-register from GitHub, destroy LXC, clear host-side state).
#   2. Re-run ansible/playbooks/runners.yml to recreate all runners
#      against the new profile (which now points at lxdbr-runners).
#
# This is NOT a recurring tool. Once Phase 5 is applied and the fleet
# has been migrated once, it does not need to run again. The script
# stays in-tree as documentation of the migration step.
#
# Usage:
#   ./scripts/phase-5-migrate-runners.sh                # ask before each runner
#   ./scripts/phase-5-migrate-runners.sh --yes          # no prompts
#
# Requirements:
#   - Run from the repo root.
#   - `gh`, `lxc`, `jq`, `ansible-playbook` available.
#   - Substrate has already been applied (lxdbr-runners exists,
#     ci-light / ci-heavy profiles already point at it).
#   - $CI_FLEET_ORG (or default 'bmckenziedev') is the org to
#     de-register runners from. Honoured by nuke-runner.sh.

set -euo pipefail

assume_yes=0
if [[ "${1:-}" == "--yes" ]]; then
    assume_yes=1
fi

if [[ ! -f ansible/inventory/production/group_vars/lxd_hosts/runners.yml ]]; then
    echo "error: run this from the repo root" >&2
    exit 2
fi

need() {
    command -v "$1" >/dev/null 2>&1 || {
        echo "missing required tool: $1" >&2
        exit 2
    }
}
need gh
need lxc
need jq
need ansible-playbook

# Pull the runner names out of the inventory. Each entry in the YAML
# list is `- name: foo`; grep is sufficient and avoids a YAML parser
# dependency.
mapfile -t runners < <(
    grep -E '^\s*-\s+name:\s+' \
        ansible/inventory/production/group_vars/lxd_hosts/runners.yml \
        | sed -E 's/^\s*-\s+name:\s+//; s/\s*$//'
)

if [[ "${#runners[@]}" -eq 0 ]]; then
    echo "error: no runners found in runners.yml" >&2
    exit 1
fi

echo "== Phase 5 runner migration =="
echo "Runners to recycle (${#runners[@]}):"
for r in "${runners[@]}"; do
    echo "  - $r"
done
echo
echo "This will:"
echo "  1. De-register each runner from GitHub and destroy its LXC."
echo "  2. Re-apply ansible/playbooks/runners.yml to recreate them"
echo "     on lxdbr-runners (10.50.1.0/24)."
echo

if [[ "$assume_yes" -ne 1 ]]; then
    read -r -p "Proceed? [yN] " ans
    case "$ans" in
        y|Y|yes|YES) ;;
        *) echo "aborted"; exit 1 ;;
    esac
fi

for r in "${runners[@]}"; do
    echo
    echo "-- nuking ${r} --"
    ./scripts/nuke-runner.sh "$r"
done

echo
echo "-- re-applying runners.yml --"
ansible-playbook -i ansible/inventory/production \
    ansible/playbooks/runners.yml --diff

echo
echo "Phase 5 migration complete. Verify with:"
echo "  ./scripts/fleet-summary.sh"
echo "  lxc list -c ns4"
echo "  gh workflow run network-isolation-verify.yml"
