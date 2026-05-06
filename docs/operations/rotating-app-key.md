# Rotating the GitHub App private key

Cadence: every 90 days, or immediately on suspected compromise.

The rotation is **zero-downtime** if performed in this order: generate the
new key first (both keys are valid simultaneously while the App allows it),
deploy it to auth-helper, *then* revoke the old one.

## Prerequisites

- Org admin access to the `ci-fleet-mgr` GitHub App settings.
- Operator's age private key (for Vault decryption).
- SSH access to `app-1`.

## Procedure

### 1. Generate a new private key

In GitHub: **Org settings → Developer settings → GitHub Apps →
ci-fleet-mgr → Private keys → Generate a private key.**

A `.pem` is downloaded to your machine. Move it somewhere temporary and
*not* into the repo:

```bash
mv ~/Downloads/ci-fleet-mgr.*.private-key.pem /tmp/ci-fleet-mgr.new.pem
chmod 0400 /tmp/ci-fleet-mgr.new.pem
```

The old key is still valid. The App now has two active keys.

### 2. Re-vault the new key

```bash
cd /path/to/ci-fleet
ansible-vault encrypt \
  --vault-password-file scripts/vault-pw \
  --output ansible/inventory/production/group_vars/all/vault.yml.new \
  /tmp/ci-fleet-mgr.new.pem
```

(In practice the vault.yml file holds the key under a YAML key, e.g.,
`github_app_private_key:`. The seed-vault and rotate-app-key wrapper
scripts handle this — see `scripts/rotate-app-key.sh` once Phase 1
lands.)

Replace the existing vault file:

```bash
mv ansible/inventory/production/group_vars/all/vault.yml.new \
   ansible/inventory/production/group_vars/all/vault.yml
```

Securely shred the local plaintext copy:

```bash
shred -u /tmp/ci-fleet-mgr.new.pem
```

### 3. Commit the re-vaulted file

```bash
git checkout -b chore/rotate-app-key-$(date +%Y-%m-%d)
git add ansible/inventory/production/group_vars/all/vault.yml
git commit -m "chore(security): rotate GitHub App private key"
git push -u origin HEAD
```

Open a PR. Review checks the encrypted diff (a one-line vault blob
change). Merge.

### 4. Deploy to auth-helper

```bash
ansible-playbook -i ansible/inventory/production ansible/playbooks/site.yml \
  --tags auth-helper
```

The role re-mounts the new key into the container and restarts
`auth-helper`. Verify:

```bash
ssh app-1 -- 'lxc exec auth-helper -- systemctl status auth-helper'
ssh app-1 -- 'curl -fsS http://10.50.0.5:8080/healthz'
```

Test a registration token end-to-end:

```bash
ssh app-1 -- 'curl -fsS -X POST http://10.50.0.5:8080/registration-token \
  -H "Content-Type: application/json" -d "{\"class\":\"light\"}" | jq'
```

You should get a non-empty `token` and an `expires_at` ~60 seconds out.

### 5. Revoke the old key

In GitHub: **App settings → Private keys → Delete** for the older `.pem`.

This step is the actual security event. Don't skip it. Don't do it
*before* step 4 — runners will fail to register if the old key is
revoked while auth-helper still has it.

### 6. Confirm fleet health

- Grafana → ci-fleet-overview → registered runners count = expected.
- Trigger a small CI job; confirm it picks up and completes.

## Rollback

If step 4 deploys a broken key (typo, wrong file, etc.):

1. `git revert` the rotation commit.
2. Re-deploy with `--tags auth-helper`.
3. The old key is still valid (you haven't done step 5 yet).
4. Investigate. Re-attempt rotation.

If you've already revoked the old key (step 5) and the new one is broken:

1. Generate a third key in the App settings.
2. Repeat steps 2–5 with that third key.

## On suspected compromise

Steps 1, 2, 3, 4, 5 — same procedure, just executed urgently. Then:

- Audit auth-helper logs for the rotation window
  (`lxc exec auth-helper -- journalctl --since "..." -u auth-helper`).
- Check the GitHub App's installation activity (Org settings → Audit log).
- File a private vulnerability advisory documenting the incident.
