#!/bin/sh
# Point this clone's Git hooks at scripts/git-hooks so they travel with the
# repository instead of living in the untracked .git/hooks directory.
#
# Run once per clone. Safe to re-run.
set -eu

repo_root=$(git rev-parse --show-toplevel)
hooks_dir="$repo_root/scripts/git-hooks"

chmod +x "$hooks_dir"/* 2>/dev/null || true
git config core.hooksPath "$hooks_dir"

# Print the value relative to the repository root. Git stores an absolute path
# here, and echoing it would put a developer's home directory into any log, CI
# output or issue this script is pasted into.
echo "core.hooksPath = scripts/git-hooks"
echo "installed hooks:"
for hook in "$hooks_dir"/*; do
    [ -f "$hook" ] && echo "  $(basename "$hook")"
done