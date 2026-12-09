#!/usr/bin/env bash
# Optional image-only preparation; never start a service or create .env.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted ]]
case "${GITHUB_JOB:-}" in
  store_runtime|serial_store_runtime) ;;
  *) exit 2 ;;
esac
[[ -n "${GITHUB_RUN_ID:-}" && ! -e .env && ! -L .env ]]
# The checked-in image references are digest pinned; keep normal pull verification.
python3 scripts/bci_dependencies.py
started=$SECONDS
rc=0
timeout --kill-after=5s 40s docker compose --env-file .env.example -f compose.yaml --profile tools pull db wordpress cli || rc=$?
printf 'BCI_TIMING store_prefetch_seconds=%s exit=%s\n' "$((SECONDS-started))" "$rc"
exit "$rc"
