#!/usr/bin/env bash
# Bumps the version in pyproject.toml, commits it and tags it.
# Usage: scripts/release.sh patch|minor|major
set -euo pipefail
cd "$(dirname "$0")/.."

case "${1:-}" in
  patch | minor | major) ;;
  *) echo "Usage : $0 patch|minor|major" >&2; exit 2 ;;
esac
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "Des changements ne sont pas commités : commitez-les d'abord." >&2
  exit 1
fi

uv version --bump "$1" --no-sync
version="$(uv version --short)"
git commit -q -m "chore: version $version" -- pyproject.toml uv.lock
git tag -a "v$version" -m "v$version"
echo "Version $version créée. Pour la publier : git push --follow-tags"
