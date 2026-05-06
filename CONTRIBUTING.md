# Contributing

Conventions for changes to ci-fleet.

## Before you start

```bash
pre-commit install
```

This wires in `ansible-lint`, `yamllint`, `shellcheck`, and `gitleaks` as
git hooks. They run on every commit. Don't bypass them with `--no-verify`.

## Commits

[Conventional Commits](https://www.conventionalcommits.org/). Types we use:

- `feat:` new capability (a role, a playbook, a script, a dashboard).
- `fix:` corrects broken behavior.
- `refactor:` no behavior change; structural improvement.
- `docs:` README, ARCHITECTURE, ADRs, ops docs.
- `chore:` deps, lint config, CI scaffolding.
- `test:` molecule scenarios, verification scripts.

Scope is optional but encouraged when it helps:

```
feat(github_runner): pin runner binary by sha256
fix(nftables): drop reflected packets from prod subnet
docs(adr): add ADR-0008 for autoscaling via workflow_job webhook
```

Subject line ≤ 72 chars, imperative mood, no trailing period. Body
explains *why*. Wrap at 72.

## Branches

- `main` is the trunk. Always green (CI gates merge).
- Feature branches: `feat/<short-slug>`, `fix/<short-slug>`,
  `docs/<short-slug>`. Keep them short-lived.

## Pull requests

- Open as draft until lint + molecule are green locally.
- PR description: what changed, why, how it was tested. Link the ADR if
  one was added.
- One reviewer minimum. CI must pass before merge.
- Squash-merge. The squashed commit message is the PR title + body.

## Architecture decisions (ADRs)

**Every architectural decision needs an ADR.** Definition of "architectural":
anything that affects another component's design, anyone's mental model of
how the system works, or anyone's ability to change something later.

Examples that need ADRs:
- Choosing between two libraries for the auth-helper.
- Adding or removing a runner class.
- Changing the network segmentation model.
- Replacing Ansible Vault with something else.

Examples that don't:
- Bumping a dependency version.
- Renaming a variable.
- Fixing a typo in a Jinja template.

### Process

1. Copy `docs/decisions/_template.md` to
   `docs/decisions/NNNN-short-slug.md`. Number is the next free integer.
2. Fill in **Context**, **Decision**, **Consequences**, **Alternatives**.
3. Submit in the same PR as the implementation, or in a standalone PR
   first if you want a decision approved before coding.
4. Status starts at `proposed`. Reviewer flips to `accepted` on merge.
5. ADRs are immutable once accepted. Reverse a decision by writing a new
   ADR that supersedes the old one and updating the old one's status to
   `superseded by NNNN`.

The `adr-check` workflow rejects PRs whose ADR files don't follow the
template structure.

## Roles

Every role under `ansible/roles/<role>/` has:

- `defaults/main.yml` — variables with sensible defaults.
- `tasks/main.yml` — entry point.
- `meta/main.yml` — dependencies and platforms.
- `handlers/main.yml` — restart triggers if any.
- `README.md` — purpose, vars table, dependencies, usage example.
- `molecule/default/` — at least the default scenario, with idempotence
  and verify steps.

A role is **done** when:

- Lint passes.
- Molecule converge + idempotence + verify all green.
- README documents every var the role accepts.

## Local testing

```bash
# Lint everything.
pre-commit run --all-files

# Run molecule for a specific role.
cd ansible
molecule test -s github_runner

# Dry-run a playbook against production inventory.
ansible-playbook -i inventory/production playbooks/site.yml --check --diff
```

## Filing issues

- Bug: include the playbook command, full output, and expected vs. actual.
- Feature: state the use case, not the solution. Solutions are decided
  via ADR.

## Style

- YAML: 2-space indent. `---` document start. Lists indented under their
  key. `yamllint --strict` is the source of truth.
- Bash: `set -euo pipefail` at the top of every script. `shellcheck`
  clean.
- Python (auth-helper): `ruff` for lint and format. Type hints on public
  functions. Tests with `pytest`.
- Markdown: 80-col soft wrap, no trailing whitespace, ATX headings.
