#!/usr/bin/env bash
# Sync an Obsidian vault through a PRIVATE git repo.
# Usage: vault-sync.sh "/home/you/Documents/Dylan Brain"
# Safe to run on a timer: it commits, pulls with rebase, then pushes.
# If a pull hits a conflict it stops and leaves the vault untouched for you.
set -euo pipefail

VAULT="${1:?usage: vault-sync.sh /path/to/vault}"
cd "$VAULT"

if [ ! -d .git ]; then
  echo "Not a git repo yet. One-time setup:"
  echo "  cd \"$VAULT\" && git init -b main && git remote add origin <your PRIVATE repo url>"
  exit 1
fi

# Never sync over an unfinished merge or rebase.
if [ -d .git/rebase-merge ] || [ -d .git/rebase-apply ] || [ -f .git/MERGE_HEAD ]; then
  echo "A merge/rebase is in progress in $VAULT. Finish it first." >&2
  exit 1
fi

git add -A
git diff --cached --quiet || git commit -q -m "vault sync $(hostname) $(date '+%Y-%m-%d %H:%M')"

if git ls-remote --exit-code -q origin main >/dev/null 2>&1 &&
   ! git pull -q --rebase --autostash origin main 2>/dev/null; then
  git rebase --abort 2>/dev/null || true
  echo "Pull had conflicts. Nothing pushed. Run 'git pull --rebase' in the vault and resolve." >&2
  exit 1
fi

git push -q origin HEAD:main
echo "Synced $(git log -1 --format='%h %s')"
