#!/usr/bin/env bash
# CI-only APT transport tuning; never change a persistent/self-hosted OS.
set -euo pipefail
cache_hit="${1:-}"
started=$SECONDS
source_mode=default
sources=/etc/apt/sources.list.d/ubuntu.sources
apt_conf=/etc/apt/apt.conf.d/99-bci-playwright-network
scratch=
changed_sources=0
changed_conf=0
cleanup() {
  local result=$? restore_failed=0
  trap - EXIT
  if [[ "$changed_sources" == 1 ]]; then
    sudo install -m 0644 "$scratch/original.sources" "$sources" || restore_failed=1
  fi
  if [[ "$changed_conf" == 1 ]]; then
    sudo rm -- "$apt_conf" || restore_failed=1
  fi
  if [[ -n "$scratch" ]]; then rm -f -- "$scratch/original.sources" "$scratch/optimized.sources" "$scratch/network.conf"; rmdir -- "$scratch" || restore_failed=1; fi
  if [[ "$restore_failed" == 1 ]]; then result=1; fi
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    printf 'BCI_TIMING chromium_system_seconds=%s source=%s exit=%s\n' \
      "$((SECONDS-started))" "$source_mode" "$result" >> "$GITHUB_STEP_SUMMARY"
  fi
  exit "$result"
}
trap cleanup EXIT

# Limit tuning to ephemeral GitHub-hosted Noble x64 runners.
if [[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted \
      && "${RUNNER_OS:-}" == Linux && "${RUNNER_ARCH:-}" == X64 ]]; then
  if grep -qx 'VERSION_CODENAME=noble' /etc/os-release; then
    [[ -n "${RUNNER_TEMP:-}" && -d "$RUNNER_TEMP" ]]
    [[ ! -e "$apt_conf" && ! -L "$apt_conf" ]]
    scratch=$(mktemp -d "$RUNNER_TEMP/bci-apt.XXXXXXXX")
    chmod 700 "$scratch"
    if [[ -f "$sources" && ! -L "$sources" ]] \
        && [[ "$(stat -c '%u:%g:%a' "$sources")" == 0:0:644 ]]; then
      cp -- "$sources" "$scratch/original.sources"
      python3 scripts/bci_apt_mirror.py "$scratch/original.sources" "$scratch/optimized.sources"
      if ! cmp -s "$scratch/original.sources" "$scratch/optimized.sources"; then
        changed_sources=1
        sudo install -m 0644 "$scratch/optimized.sources" "$sources"
        source_mode=ubuntu-official-https
      fi
    fi
    cat > "$scratch/network.conf" <<'APT'
Acquire::http::Timeout "20";
Acquire::https::Timeout "20";
Acquire::Retries "2";
APT
    changed_conf=1
    sudo install -m 0644 "$scratch/network.conf" "$apt_conf"
  fi
fi

# A cache hit only avoids browser downloads, not OS dependency verification.
if [[ "$cache_hit" == true ]]; then
  qa/node_modules/.bin/playwright install-deps chromium
else
  qa/node_modules/.bin/playwright install --with-deps chromium
fi
