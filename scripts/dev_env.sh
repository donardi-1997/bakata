#!/usr/bin/env bash
# Usage:  source scripts/dev_env.sh
# Exports the centralized Bakatá caches and repo-local tool shims.
_repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
eval "$(python3 "$_repo/scripts/dev_cache.py" --shell bash)"
export PATH="$_repo/tools/bin:$HOME/.local/bin:$PATH"
echo "Bakatá dev environment ready (caches: ${UV_CACHE_DIR:-unset})"
unset _repo
