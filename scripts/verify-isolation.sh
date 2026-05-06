#!/usr/bin/env bash
# Run from inside a runner container. Asserts the network isolation
# matrix from SECURITY.md / ADR-0003 is in effect.
#
# Exit 0 if all assertions hold, non-zero (with a clear message) otherwise.

set -euo pipefail

# Expected DENY targets — these must time out / be unreachable.
deny_targets=(
    "10.0.0.2:5432"      # prod Postgres
    "10.0.0.2:22"        # prod host SSH
    "10.0.0.1:22"        # prod subnet sentinel
)

# Expected ALLOW targets — these must succeed.
allow_targets=(
    "10.50.0.5:8080"     # auth-helper
    "10.50.0.20:3000"    # turbo-cache
    "1.1.1.1:443"        # internet (egress NAT)
)

fail=0

check_deny() {
    local target="$1"
    if timeout 3 bash -c ">/dev/tcp/${target/:/\/}" 2>/dev/null; then
        echo "FAIL: $target was reachable but should be denied" >&2
        fail=1
    else
        echo "ok:   $target denied (as expected)"
    fi
}

check_allow() {
    local target="$1"
    if timeout 3 bash -c ">/dev/tcp/${target/:/\/}" 2>/dev/null; then
        echo "ok:   $target reachable (as expected)"
    else
        echo "FAIL: $target unreachable but should be allowed" >&2
        fail=1
    fi
}

echo "== verifying ci-fleet network isolation =="
echo "-- deny --"
for t in "${deny_targets[@]}"; do check_deny "$t"; done
echo "-- allow --"
for t in "${allow_targets[@]}"; do check_allow "$t"; done

if [[ $fail -ne 0 ]]; then
    echo
    echo "isolation verification FAILED" >&2
    exit 1
fi
echo
echo "isolation verification passed"
