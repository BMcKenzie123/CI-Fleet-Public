#!/usr/bin/env bash
# Operator wrapper: scale a runner class up by one and apply.
#
# Usage:
#   ./scripts/add-runner.sh --class light
#   ./scripts/add-runner.sh --class heavy
#
# Phase 0: validates inputs and prints the playbook command. Implementation
# of in-place inventory edits lands in Phase 3 alongside the lxd_container
# role.

set -euo pipefail

usage() {
    cat <<EOF
Usage: $0 --class <light|heavy>

Scales the named runner class up by one in the production inventory and
runs ansible-playbook runners.yml.
EOF
    exit 2
}

class=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --class) class="${2:-}"; shift 2 ;;
        -h|--help) usage ;;
        *) echo "unknown arg: $1" >&2; usage ;;
    esac
done

case "$class" in
    light|heavy) ;;
    *) echo "error: --class must be 'light' or 'heavy'" >&2; usage ;;
esac

repo_root="$(cd "$(dirname "$0")/.." && pwd)"
echo "Phase 3 stub. Once implemented, this would:"
echo "  1. Increment ci_runners.${class} in"
echo "     ${repo_root}/ansible/inventory/production/group_vars/ci_hosts/vars.yml"
echo "  2. Run:"
echo "     ansible-playbook -i ${repo_root}/ansible/inventory/production \\"
echo "       ${repo_root}/ansible/playbooks/runners.yml"
