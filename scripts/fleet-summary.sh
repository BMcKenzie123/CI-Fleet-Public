#!/usr/bin/env bash
# Curated fleet view: counts by class, busy vs idle, recent jobs.
# Stricter than runner-status.sh — that one shows the raw two-column
# "GitHub vs LXC" layout; this one rolls up the same data into the
# numbers an operator actually wants at a glance:
#
#   - How many runners GitHub thinks we have, broken down by class.
#   - How many are online vs offline.
#   - How many are currently running a job (busy) vs idle.
#   - How many LXCs the host has running, by class.
#
# When the fleet is healthy and idle, the GitHub side and the host side
# agree on the per-class counts. When they disagree, see runner-status.sh
# for the row-by-row diagnostic.
#
# Usage:
#   ./scripts/fleet-summary.sh
#
# Requirements:
#   - `gh` CLI authenticated against the org (admin:org scope).
#   - `lxc` available to the operator.
#   - `jq` for output formatting.

set -euo pipefail

ORG="${CI_FLEET_ORG:-bmckenziedev}"

need() {
    command -v "$1" >/dev/null 2>&1 || {
        echo "missing required tool: $1" >&2
        exit 2
    }
}
need gh
need lxc
need jq

# ---- GitHub side --------------------------------------------------------
runners_json="$(gh api --paginate "/orgs/${ORG}/actions/runners")"

count_label() {
    # Count runners whose label set contains the given label.
    local label="$1"
    printf '%s' "$runners_json" \
        | jq --arg label "$label" '
            [.runners[]?
             | select((.labels // []) | map(.name) | index($label))]
            | length'
}

count_status() {
    # Count runners whose .status matches AND that carry the given label
    # (so we can break "online" down by class).
    local status="$1" label="$2"
    printf '%s' "$runners_json" \
        | jq --arg status "$status" --arg label "$label" '
            [.runners[]?
             | select(.status == $status)
             | select((.labels // []) | map(.name) | index($label))]
            | length'
}

count_busy() {
    local label="$1"
    printf '%s' "$runners_json" \
        | jq --arg label "$label" '
            [.runners[]?
             | select(.busy == true)
             | select((.labels // []) | map(.name) | index($label))]
            | length'
}

light_total="$(count_label light)"
heavy_total="$(count_label heavy)"
light_online="$(count_status online light)"
heavy_online="$(count_status online heavy)"
light_busy="$(count_busy light)"
heavy_busy="$(count_busy heavy)"

echo "== GitHub fleet summary (org: ${ORG}) =="
printf 'class   total  online  busy\n'
printf 'light   %5s  %6s  %4s\n' "$light_total" "$light_online" "$light_busy"
printf 'heavy   %5s  %6s  %4s\n' "$heavy_total" "$heavy_online" "$heavy_busy"

# ---- Host side ----------------------------------------------------------
echo
echo "== LXC containers on host (RUNNING only) =="
# `lxc list` returns the table; we filter on STATUS=RUNNING and bucket
# by name prefix to mirror the GitHub-side breakdown.
lxc_running="$(lxc list --format=csv -c=ns)"
lxc_light=$(printf '%s\n' "$lxc_running" \
    | awk -F, '$1 ~ /^runner-light-/ && $2 == "RUNNING"' | wc -l)
lxc_heavy=$(printf '%s\n' "$lxc_running" \
    | awk -F, '$1 ~ /^runner-heavy-/ && $2 == "RUNNING"' | wc -l)

printf 'class   running\n'
printf 'light   %7s\n' "$lxc_light"
printf 'heavy   %7s\n' "$lxc_heavy"

# ---- Drift check --------------------------------------------------------
echo
if [[ "$light_total" -ne "$lxc_light" || "$heavy_total" -ne "$lxc_heavy" ]]; then
    echo "WARNING: GitHub and host disagree on per-class counts."
    echo "         Run scripts/runner-status.sh for the row-by-row view."
else
    echo "ok: GitHub and host agree on per-class counts."
fi
