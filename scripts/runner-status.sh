#!/usr/bin/env bash
# Side-by-side view of "what GitHub thinks the runners look like" and
# "what app-1 actually has running". The two should agree under normal
# operation. When they disagree:
#   - Runner shows on GitHub but no LXC: orphaned registration (use
#     ./scripts/nuke-runner.sh to clean up).
#   - LXC running but no GitHub registration: runner failed to register
#     this cycle; check journalctl -u github-runner inside the LXC and
#     auth-helper /healthz.
#
# auth-helper does not (and intentionally will not) expose a list-runners
# endpoint — its only mint is registration tokens, scoped to creating
# runners, not enumerating them. So we use the org-level GitHub API via
# the operator's `gh` CLI for the GitHub side.
#
# Usage:
#   ./scripts/runner-status.sh                    # all runners
#   ./scripts/runner-status.sh runner-01          # one runner
#
# Requirements:
#   - `gh` CLI authenticated against the org (or a $GITHUB_TOKEN env var
#     with admin:org scope).
#   - `lxc` available to the operator.
#   - `jq` for output formatting.

set -euo pipefail

ORG="${CI_FLEET_ORG:-bmckenziedev}"
filter="${1:-}"

need() {
    command -v "$1" >/dev/null 2>&1 || {
        echo "missing required tool: $1" >&2
        exit 2
    }
}
need gh
need lxc
need jq

echo "== GitHub runners (org: ${ORG}) =="
# --paginate handles >30 runners (we won't have that many for a while
# but better to be correct now than rewrite this on the day we do).
gh api --paginate "/orgs/${ORG}/actions/runners" \
    | jq -r --arg name "$filter" '
        .runners // []
        | map(select($name == "" or .name == $name))
        | (["NAME","STATUS","BUSY","LABELS","OS"] | @tsv),
          (.[] | [
            .name,
            .status,
            (.busy | tostring),
            ((.labels // []) | map(.name) | join(",")),
            .os
          ] | @tsv)
    ' | column -t -s $'\t'

echo
echo "== LXC containers on host =="
# Only show containers whose names start with "runner-" (Phase 3
# convention) or that the caller named explicitly. lxc list takes a
# regex via --format=csv + filter, but a post-filter is simpler.
if [[ -n "$filter" ]]; then
    lxc list "^${filter}$" --columns=ns4tS --format=table
else
    lxc list "^runner-" --columns=ns4tS --format=table
fi

echo
echo "Hint: a runner that appears on GitHub but not in lxc list is"
echo "      orphaned — clean it up with ./scripts/nuke-runner.sh."
