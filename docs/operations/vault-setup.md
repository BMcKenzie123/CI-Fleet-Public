# Vault setup

Where the Ansible Vault password lives, how it's referenced, and how to
rotate it.

## Convention

The vault passphrase lives at:

```
~/.config/ci-fleet/vault-pass
```

— that is, `$HOME/.config/ci-fleet/vault-pass` on the operator account.
On `app-1` the operator account is `bqmck`, so the absolute path is
`/home/bqmck/.config/ci-fleet/vault-pass`. The path itself is not a
secret; the **contents of the file** are.

The path is wired into `ansible/ansible.cfg`:

```ini
[defaults]
vault_password_file = ~/.config/ci-fleet/vault-pass
```

So `ansible-playbook`, `ansible-vault view`, and `ansible-vault edit`
all just work — no `--vault-password-file` flag needed.

## File layout

```
~/.config/ci-fleet/
└── vault-pass        # 0600, owned by operator. One line, no newline.
```

Permissions:

```bash
chmod 600 ~/.config/ci-fleet/vault-pass
```

The file should contain exactly the AES256 passphrase used to encrypt
`ansible/inventory/production/group_vars/all/vault.yml`. Anything else
(trailing whitespace, comments, multiple lines) breaks decryption.

## Initial seed (new operator workstation)

If you are setting up a clean machine that doesn't have the vault
passphrase yet:

1. Receive the passphrase from another operator out-of-band (Signal,
   1Password share — **never** email or chat).
2. `mkdir -p ~/.config/ci-fleet && chmod 700 ~/.config/ci-fleet`.
3. Write the passphrase: `printf '%s' '<passphrase>' >
   ~/.config/ci-fleet/vault-pass`. Note the lack of trailing newline;
   `printf` is correct here, `echo` would append one.
4. `chmod 600 ~/.config/ci-fleet/vault-pass`.
5. Verify: `ansible-vault view ansible/inventory/production/group_vars/all/vault.yml`
   should print plaintext keys and exit 0.

## What's in the vault

```yaml
vault_github_app_id: "<APP_ID>"
vault_github_installation_id: "<INSTALLATION_ID>"
vault_github_org_name: "<ORG_NAME>"
```

`vars.yml` (unencrypted, alongside `vault.yml`) references these as
`{{ vault_github_app_id }}` etc. — the actual numeric IDs only ever
appear inside the encrypted file.

## Rotating the vault passphrase

Rotate when an operator with access leaves, or on suspected leak:

```bash
# 1. Pick a new passphrase and store it temporarily.
NEW=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')

# 2. Rekey the vault file.
ansible-vault rekey \
  --new-vault-password-file <(printf '%s' "$NEW") \
  ansible/inventory/production/group_vars/all/vault.yml

# 3. Replace the local password file.
printf '%s' "$NEW" > ~/.config/ci-fleet/vault-pass
chmod 600 ~/.config/ci-fleet/vault-pass

# 4. Distribute the new passphrase to remaining operators out-of-band.

# 5. Commit the rekeyed vault.yml. The diff will be a one-line
#    ciphertext change.
git add ansible/inventory/production/group_vars/all/vault.yml
git commit -m "chore(security): rotate vault passphrase"
```

Order matters: rekey before replacing the local file. If you replace
the file first, ansible-vault will fail to decrypt with the new
password (the file is still encrypted with the old one).

## Rotating the GitHub App private key

That's a **different** rotation — see
[rotating-app-key.md](rotating-app-key.md) and
[scripts/rotate-app-key.sh](../../scripts/rotate-app-key.sh). The
vault passphrase encrypts the *file*; the App private key is the
contents *inside* the file (or, in our layout, the IDs that prove
identity to GitHub). Rotating one does not rotate the other.

## Why this layout

- `vault_password_file` in `ansible.cfg` keeps every operator command
  consistent — no one has to remember `--vault-password-file` flags or
  shell aliases.
- Putting the file under `~/.config/` follows the XDG convention and
  keeps it out of the repo and out of `$HOME` root.
- One-line, no-newline passphrase matches what `ansible-vault` writes
  by default, so `printf` round-trips cleanly.
- The file is per-operator, never committed; only the encrypted
  ciphertext lands in git.
