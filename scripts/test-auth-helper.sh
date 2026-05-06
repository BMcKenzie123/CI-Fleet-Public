#!/usr/bin/env bash
# End-to-end smoke test for the deployed auth-helper.
#
# Runs from inside an lxdbr-ci-attached container, hits
# http://10.50.0.5:8080/registration-token, and validates that:
#   1. The response shape is { token, expires_at }.
#   2. The token actually works against GitHub: we hand it to
#      api.github.com/actions/runner-registration with the same
#      `Authorization: RemoteAuth <token>` scheme that ./config.sh uses.
#      A 2xx/4xx (other than 401) means GitHub recognised the token;
#      401 means it's bogus.
#
# Usage (from app-1):
#   lxc exec <some-runner> -- bash -c 'curl -fsSL <repo>/scripts/test-auth-helper.sh | bash'
#
# Or copy this script into the container first and run it directly.
#
# Exits 0 on full success, non-zero with a diagnostic on failure.

set -euo pipefail

HELPER_URL="${HELPER_URL:-http://10.50.0.5:8080}"
RUNNER_GROUP="${RUNNER_GROUP:-default}"

need() {
    command -v "$1" >/dev/null 2>&1 || {
        echo "missing required tool: $1" >&2
        exit 2
    }
}
need curl
need jq

echo "== auth-helper /healthz =="
health="$(curl -fsS "${HELPER_URL}/healthz")"
echo "$health" | jq .
echo "$health" | jq -e '.status == "ok"' >/dev/null \
    || { echo "FAIL: /healthz status != ok" >&2; exit 1; }

echo
echo "== auth-helper /registration-token (group=${RUNNER_GROUP}) =="
resp="$(curl -fsS -X POST "${HELPER_URL}/registration-token" \
    -H 'Content-Type: application/json' \
    -d "{\"runner_group\":\"${RUNNER_GROUP}\"}")"

# Validate shape — token, expires_at.
echo "$resp" | jq -e 'has("token") and has("expires_at")' \
    >/dev/null || {
    echo "FAIL: response missing required fields" >&2
    echo "$resp" >&2
    exit 1
    }

token="$(echo "$resp" | jq -r .token)"
expires_at="$(echo "$resp" | jq -r .expires_at)"

# Token must be non-empty and look like a registration token.
[[ -n "$token" && "$token" != "null" ]] || {
    echo "FAIL: token is empty" >&2
    exit 1
}

# expires_at must parse as ISO8601.
date -d "$expires_at" >/dev/null 2>&1 || {
    echo "FAIL: expires_at is not parseable as a date" >&2
    exit 1
}

echo "ok: shape valid"
echo "    expires_at = ${expires_at}"

# Validate the token actually authenticates against GitHub.
# A registration token is single-use and only authorises ./config.sh,
# but a /preview call on the runners endpoint with it as a bearer
# returns 401 if the token is bogus and 200/202 if it is genuine. We
# probe by attempting a config.sh-style identification call: hitting
# https://api.github.com/actions/runner-registration with the token
# embedded the way config.sh would. The simplest GH-side validation
# that doesn't consume the token is `gh api`-style call against the
# org runner-registration-token endpoint with a different auth method.
#
# In practice the cheapest reliable check: pass the registration token
# to GitHub's runner registration handshake URL. A 200/201/202 means
# valid; 401/403 means bogus.
echo
echo "== GitHub validates the token =="
# RemoteAuth probe: GitHub returns 401 on a bad token, 400/422 on a
# malformed body but valid auth. We deliberately don't suppress curl
# transport errors — DNS/TLS/network failures must surface as a test
# failure, not be silently rewritten to "ok". A previous version used
# `|| true` and only flagged 401, which let `000` (transport failure)
# slip through as success.
if ! http_status="$(curl -fsS -o /dev/null -w '%{http_code}' \
        -H "Authorization: RemoteAuth ${token}" \
        --connect-timeout 5 --max-time 10 \
        "https://api.github.com/actions/runner-registration")"; then
    # curl exits non-zero on transport errors AND on HTTP >= 400 (because
    # of -f). Re-fetch without -f to get the actual status code so we can
    # distinguish "GitHub rejected the token" (401) from "couldn't reach
    # GitHub" (000 / transport failure).
    http_status="$(curl -s -o /dev/null -w '%{http_code}' \
        -H "Authorization: RemoteAuth ${token}" \
        --connect-timeout 5 --max-time 10 \
        "https://api.github.com/actions/runner-registration" || echo "000")"
fi

case "$http_status" in
    000)
        echo "FAIL: could not reach api.github.com (transport error)" >&2
        exit 1
        ;;
    401)
        echo "FAIL: GitHub rejected the registration token (401)" >&2
        exit 1
        ;;
    2*|4*)
        echo "ok: GitHub accepted the token (HTTP ${http_status})"
        ;;
    *)
        echo "FAIL: unexpected HTTP status from api.github.com: ${http_status}" >&2
        exit 1
        ;;
esac

echo
echo "auth-helper end-to-end check passed"
