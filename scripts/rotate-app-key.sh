#!/usr/bin/env bash
# Rotate the GitHub App private key.
#
# Usage:
#   ./scripts/rotate-app-key.sh /path/to/new-key.pem
#
# This is a runbook with inline ansible commands. Generation of the new
# key in the GitHub UI and revocation of the old key remain manual by
# design — those are the actual security events and require a human.
# Everything mechanical (move into place, set perms, redeploy
# auth-helper, verify) is automated below.
#
# Procedure (long form): docs/operations/rotating-app-key.md.

set -euo pipefail

if [[ $# -ne 1 ]]; then
    cat <<USAGE >&2
Usage: $0 <path-to-new-key.pem>

Steps performed:
  1. Validate the .pem is a parseable RSA private key.
  2. Move it to /etc/ci-fleet/gh-app.pem (root:root, 0600).
  3. Re-run the auth-helper play (replays mount + restart + healthcheck).
  4. Verify /healthz reports installation_valid=true after a token mint.
  5. Print a reminder to revoke the OLD key in GitHub App settings.

Pre-requisites:
  - You have just generated a new private key in the GitHub App
    settings UI. Both keys are valid simultaneously.
  - You are running this on app-1 as a user with sudo.
USAGE
    exit 2
fi

new_key="$1"
repo_root="$(cd "$(dirname "$0")/.." && pwd)"
target="/etc/ci-fleet/gh-app.pem"

# 1. Validate.
if [[ ! -f "$new_key" ]]; then
    echo "error: $new_key not found" >&2
    exit 1
fi
if ! openssl rsa -in "$new_key" -check -noout >/dev/null 2>&1; then
    echo "error: $new_key is not a valid RSA private key" >&2
    exit 1
fi

# 2. Move into place.
echo "==> installing $new_key -> $target"
sudo install -o root -g root -m 0600 "$new_key" "$target"

# 3. Redeploy auth-helper.
echo "==> redeploying auth-helper"
cd "$repo_root/ansible"
ansible-playbook playbooks/auth-helper.yml --tags auth-helper

# 4. Verify /healthz reports ok and a fresh registration token mints.
echo "==> verifying /healthz"
sleep 2
status="$(curl -fsS "http://10.50.0.5:8080/healthz" | jq -r .status)"
if [[ "$status" != "ok" ]]; then
    echo "FAIL: /healthz did not return status=ok" >&2
    exit 1
fi

echo "==> minting a registration token to confirm the new key works"
curl -fsS -X POST "http://10.50.0.5:8080/registration-token" \
    -H 'Content-Type: application/json' \
    -d '{"runner_group":"default"}' >/dev/null
valid="$(curl -fsS "http://10.50.0.5:8080/healthz" | jq -r .installation_valid)"
if [[ "$valid" != "true" ]]; then
    echo "FAIL: installation_valid != true after key rotation" >&2
    exit 1
fi

# 5. Reminder.
cat <<DONE

==> rotation succeeded

auth-helper is running on the NEW key and has minted a valid
registration token. The OLD key is still active in GitHub.

Final manual step:
  GitHub > Org settings > Developer settings > GitHub Apps >
  ci-fleet-mgr > Private keys > Delete the OLD key.

Do this only after confirming the fleet is healthy. See
docs/operations/rotating-app-key.md for the full procedure including
rollback.

Securely shred the source .pem on this machine:
  shred -u "$new_key"
DONE
