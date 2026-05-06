#!/usr/bin/env bash
# Fail if any tracked YAML under ansible/ still contains a placeholder
# token left over from scaffolding (REPLACE_ME, TODO_HASH, PASTE_ME_HERE,
# PASTE_ME, FIXME_HASH). Run as a pre-commit hook so a placeholder in
# production config can't reach merge. Tripped once already in Phase 3
# when runner_sha256 shipped as "REPLACE_ME_WITH_PINNED_HASH".
set -eu

# Word-boundary anchored to avoid matching legitimate prose like
# "replacement" or filenames; the patterns are SHOUTY by convention.
pattern='\b(REPLACE_ME|TODO_HASH|PASTE_ME_HERE|PASTE_ME|FIXME_HASH)[A-Z0-9_]*\b'

# Files to scan: arguments from pre-commit, else everything tracked.
if [ "$#" -gt 0 ]; then
  files=("$@")
else
  mapfile -t files < <(git ls-files 'ansible/**/*.yml' 'ansible/**/*.yaml')
fi

[ "${#files[@]}" -eq 0 ] && exit 0

hits=0
for f in "${files[@]}"; do
  [ -f "$f" ] || continue
  if grep -nE "$pattern" "$f"; then
    hits=1
  fi
done

if [ "$hits" -ne 0 ]; then
  echo
  echo "ERROR: placeholder token(s) found above. Replace before committing." >&2
  echo "       (See ansible/roles/github_runner/README.md for the SHA256 bump procedure.)" >&2
  exit 1
fi
