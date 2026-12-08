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
archives=
cache_status=disabled
cache_verified=0
cache_saved=0
cleanup() {
  local result=$? restore_failed=0
  trap - EXIT
  if [[ "$changed_sources" == 1 ]]; then
    sudo install -m 0644 "$scratch/original.sources" "$sources" || restore_failed=1
  fi
  if [[ "$changed_conf" == 1 ]]; then
    sudo rm -- "$apt_conf" || restore_failed=1
  fi
  if [[ -n "$archives" ]]; then
    sudo rm -rf -- "$archives" || restore_failed=1
  fi
  if [[ -n "$scratch" ]]; then rm -f -- "$scratch/original.sources" "$scratch/optimized.sources" "$scratch/network.conf"; rmdir -- "$scratch" || restore_failed=1; fi
  if [[ "$restore_failed" == 1 ]]; then result=1; fi
  local timing
  timing=$(printf 'BCI_TIMING chromium_system_seconds=%s source=%s exit=%s apt_cache=%s verified=%s saved=%s' \
    "$((SECONDS-started))" "$source_mode" "$result" "$cache_status" "$cache_verified" "$cache_saved")
  printf '%s\n' "$timing"
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    printf '%s\n' "$timing" >> "$GITHUB_STEP_SUMMARY"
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
    if [[ "${BCI_APT_CACHE_ELIGIBLE:-}" == true ]]; then
      cache="$RUNNER_TEMP/bci-apt-downloads"
      # The archive used by APT is newly created and root-owned. No cache
      # restore can replace its metadata, locks, configuration or executable code.
      archives=$(sudo mktemp -d /var/cache/apt/bci-playwright.XXXXXXXX)
      sudo chmod 0755 "$archives"
      sudo install -d -o _apt -g root -m 0700 "$archives/partial"
      printf 'Dir::Cache::archives "%s";\nAPT::Keep-Downloaded-Packages "true";\n' \
        "$archives" >> "$scratch/network.conf"
      cache_status=miss
    fi
    changed_conf=1
    sudo install -m 0644 "$scratch/network.conf" "$apt_conf"
    if [[ -n "$archives" && "${BCI_APT_CACHE_HIT:-}" == true ]]; then
      cache_status=hit-unverified
      # Fresh authenticated indexes are required before reusing any bytes.
      # Failure leaves the private archive empty and the original locked
      # Playwright install still has to pass independently.
      if sudo apt-get -o APT::Update::Error-Mode=any update; then
        cache_verified=$(sudo /usr/bin/python3 scripts/bci_apt_cache.py restore "$cache" "$archives")
        cache_status=hit-verified
      else
        cache_status=index-refresh-failed
      fi
    fi
  fi
fi

# A cache hit only avoids browser downloads, not OS dependency verification.
if [[ "$cache_hit" == true ]]; then
  qa/node_modules/.bin/playwright install-deps chromium
else
  qa/node_modules/.bin/playwright install --with-deps chromium
fi

# Cache only validated downloaded archives, after a successful dependency
# installation. A failed or empty export never authorizes skipping installation.
if [[ -n "$archives" && "${BCI_APT_CACHE_HIT:-}" != true ]]; then
  cache_saved=$(python3 scripts/bci_apt_cache.py export "$archives" "$cache")
fi
if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  printf 'apt_saved=%s\n' "$cache_saved" >> "$GITHUB_OUTPUT"
fi
