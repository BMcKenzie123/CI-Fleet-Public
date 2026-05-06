#!/usr/bin/env bash
# First-time Ansible Vault setup for ci-fleet.
#
# Usage:
#   ./scripts/seed-vault.sh
#
# Generates a Vault passphrase, encrypts it for each operator's age
# public key, and seeds an empty vault.yml so the playbooks have
# something to decrypt against.

set -euo pipefail

repo_root="$(cd "$(dirname "$0")/.." && pwd)"

# Phase 1 stub. This is what the implemented flow will do:
vault_dir="${repo_root}/ansible/inventory/production/group_vars/all"
example="${vault_dir}/vault.yml.example"
target="${vault_dir}/vault.yml"

echo "Phase 1 stub. Once implemented:"
echo "  1. Generate a 32-byte random Vault passphrase."
echo "  2. age-encrypt it to each public key listed in age-recipients.txt."
echo "  3. Write the encrypted blob to ${repo_root}/.vault-pass.age."
echo "  4. Drop a wrapper at ${repo_root}/scripts/vault-pw that, when called"
echo "     by ansible-playbook --vault-password-file, age-decrypts the blob"
echo "     against the operator's private key and prints the passphrase."
echo "  5. cp ${example} ${target}, fill in the real values, and"
echo "     ansible-vault encrypt ${target} to seal it before committing."
echo
echo "Without this, the playbooks will fail to decrypt the App private key"
echo "expected at ${target}."
