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
replay_archive=
cache_status=disabled
cache_verified=0
cache_saved=0
cache_replayed=0
cleanup() {
  local result=$? restore_failed=0
  trap - EXIT
  if [[ "$changed_sources" == 1 ]]; then
    sudo install -m 0644 "$scratch/original.sources" "$sources" || restore_failed=1
  fi
  if [[ "$changed_conf" == 1 ]]; then
    sudo rm -- "$apt_conf" || restore_failed=1
  fi
  if [[ -n "$replay_archive" ]]; then
    sudo rm -rf -- "$replay_archive" || restore_failed=1
  fi
  if [[ -n "$archives" ]]; then
    sudo rm -rf -- "$archives" || restore_failed=1
  fi
  if [[ -n "$scratch" ]]; then rm -f -- "$scratch/original.sources" "$scratch/optimized.sources" "$scratch/network.conf"; rmdir -- "$scratch" || restore_failed=1; fi
  if [[ "$restore_failed" == 1 ]]; then result=1; fi
  local timing
  timing=$(printf 'BCI_TIMING chromium_system_seconds=%s source=%s exit=%s apt_cache=%s verified=%s saved=%s replayed=%s' \
    "$((SECONDS-started))" "$source_mode" "$result" "$cache_status" "$cache_verified" "$cache_saved" "$cache_replayed")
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
    # Browser dependencies use Ubuntu packages. Scope only this ephemeral
    # runner invocation to its recognized signed Ubuntu source file.
    if [[ -f "$scratch/original.sources" ]] &&
        python3 scripts/bci_apt_mirror.py --check-ubuntu-only "$sources"; then
      printf 'Dir::Etc::sourcelist "%s";\nDir::Etc::sourceparts "-";\n' "$sources" >> "$scratch/network.conf"
      source_mode="${source_mode}+ubuntu-only"
    fi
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
# Every required CI browser suite is headless, so cache only the headless shell
# (about 40% of the full Chromium+shell install).
if [[ "$cache_hit" == true ]]; then
  qa/node_modules/.bin/playwright install-deps chromium
else
  qa/node_modules/.bin/playwright install --with-deps chromium --only-shell
fi

# Cache only validated downloaded archives, after a successful dependency
# installation. A failed or empty export never authorizes skipping installation.
if [[ -n "$archives" && "${BCI_APT_CACHE_HIT:-}" != true ]]; then
  cache_saved=$(python3 scripts/bci_apt_cache.py export "$archives" "$cache")
  # Verify the real cold-cache export can be recovered through the exact
  # privileged restore path. Reuse this run's APT indexes; do not reinstall
  # packages, make another network request, or publish from a PR.
  if [[ "$cache_saved" -gt 0 ]]; then
    replay_archive=$(sudo mktemp -d /var/cache/apt/bci-playwright-replay.XXXXXXXX)
    sudo chmod 0755 "$replay_archive"
    cache_replayed=$(sudo /usr/bin/python3 scripts/bci_apt_cache.py restore "$cache" "$replay_archive")
    if [[ "$cache_replayed" != "$cache_saved" ]]; then
      echo 'BCI APT export/restore count mismatch' >&2
      exit 1
    fi
    # Compare names and bytes to the original verified export, without
    # parsing any package. The replay archive contains only approved .debs.
    python3 - "$cache" "$replay_archive" <<'PY'
import hashlib
import sys
from pathlib import Path

def inventory(directory):
    return {p.name: hashlib.file_digest(p.open("rb"), "sha256").hexdigest()
            for p in Path(directory).glob("*.deb")}

if inventory(sys.argv[1]) != inventory(sys.argv[2]):
    raise SystemExit("BCI APT replay byte inventory mismatch")
PY
  fi
fi
if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  printf 'apt_saved=%s\n' "$cache_saved" >> "$GITHUB_OUTPUT"
fi
