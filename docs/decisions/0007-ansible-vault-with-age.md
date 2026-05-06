# 0007 — Ansible Vault with an age identity

- **Status:** accepted
- **Date:** 2026-04-27

## Context

We have to store secrets that the playbooks need (the GitHub App private
key, auth-helper config, anything else that ends up in
`group_vars/*/vault.yml`). Plaintext is not an option, and any choice
needs to be operable by one person on `app-1` today and by a handful
of people later without a rebuild.

The operator's existing Ansible playbooks in the dev repo already use
Ansible Vault + an age-encrypted passphrase wrapper for secrets
management against the same host. Reusing that pattern keeps the
mental model identical for any secret on `app-1`, regardless of which
playbook touches it. Adopting a different scheme here would mean two
secrets workflows on the same host, which is the kind of thing that
turns into "I forget which one this file uses" at 2am during an
incident.

The candidates:

1. **Ansible Vault** with a passphrase.
2. **Ansible Vault** with a vault password file fed by an **age** identity.
3. **SOPS** (Mozilla / `getsops/sops`) with age or KMS.
4. **HashiCorp Vault** as an external service.
5. **git-crypt** / **transcrypt**.

Constraints:

- Single operator at start; fleet must scale to a small team without a
  rebuild of secrets management.
- No external paid services.
- Keys must rotate; rotation must not require a reflow of every secret.
- `ansible-playbook` is the deployment tool; native integration matters.
- Must match the dev-repo pattern unless there's a specific reason not to.

## Decision

Use **Ansible Vault** for at-rest encryption, with the vault password
provided by a script that decrypts an `age`-encrypted passphrase against
the operator's age identity.

- Secrets live in `ansible/inventory/*/group_vars/*/vault.yml`, encrypted
  via Ansible Vault.
- The Vault passphrase is itself encrypted with `age` for each authorized
  operator's public key.
- A small wrapper (`scripts/seed-vault.sh` and a `vault_password_file`
  helper) reads the operator's age private key from
  `~/.config/age/keys.txt` and outputs the Vault passphrase to stdout.
- Public age recipients are checked into the repo; private keys are not.

## Consequences

### Positive

- Per-operator access: adding a new operator means adding their age
  public key as a recipient and re-encrypting the vault passphrase
  (cheap; doesn't touch the actual secrets).
- Native Ansible integration — `ansible-playbook` decrypts vault files
  in-flight, no plumbing required.
- `gitleaks` can ignore `*.vault` patterns; the encrypted blobs are safe
  to commit.
- Threshold is simple: lose the age private key → lose access to your
  copy of the passphrase. Other operators are unaffected.

### Negative

- Two layers (age → Vault) is one more step than just `sops` would be.
  Mitigated by good wrapper scripts.
- Ansible Vault encrypts whole files (or whole values via
  `ansible-vault encrypt_string`) — there's no per-line transparency.
  Diffing changes to a vault file is harder than with SOPS, which keeps
  structure visible. Acceptable trade-off for native integration.

### Neutral

- Rotating the Vault passphrase requires re-encrypting all vault files
  but does not require regenerating the underlying secrets. Documented
  in the security ops doc.

## Alternatives considered

### Option A — Ansible Vault with a static passphrase in 1Password / pass

Works. Two issues: (1) every operator needs that passphrase, and there's
no per-operator revocation short of rotating it; (2) couples us to a
specific password manager.

### Option B — SOPS with age

Excellent tool. Per-line encryption gives readable diffs. The only reason
we're not picking it is the integration tax with `ansible-playbook`:
either a `community.sops` dependency or a pre-decrypt step. Native
Ansible Vault avoids that. Easy to revisit if the diffability bites.

### Option C — HashiCorp Vault

Right answer at a different scale. Adds a service to operate, a token
lifecycle to manage, and a single point of failure in the deploy path.
Not justified for a single-host fleet.

### Option D — git-crypt

Symmetric, no per-recipient access control without effort. Can't easily
add or remove operators without rewriting history.

## References

- age: <https://github.com/FiloSottile/age>
- Ansible Vault password files:
  <https://docs.ansible.com/ansible/latest/cli/ansible-vault.html>
- ADR-0005 (GitHub App key is the canonical asset this protects).
