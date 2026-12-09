#!/usr/bin/env bash
# The committed npm lock and Playwright OS/browser checks remain mandatory.
set -euo pipefail
case "${1:-}" in ''|true|false) ;; *) exit 2 ;; esac
started=$SECONDS
export PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
python3 scripts/bci_dependencies.py
npm --prefix qa ci --ignore-scripts --no-audit --no-fund --registry=https://registry.npmjs.org
git diff --exit-code -- qa/package.json qa/package-lock.json
timing="BCI_TIMING npm_locked_seconds=$((SECONDS-started))"
printf '%s\n' "$timing"
if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
  printf '%s\n' "$timing" >> "$GITHUB_STEP_SUMMARY"
fi
exec bash scripts/bci-chromium-runtime.sh "${1:-}"
