#!/bin/bash
# Rehearsal of infra/prod4gb/install-bcc-media-timer.sh in a container: real units, failing systemctl/curl/docker shims.
# No live systemd or host is touched. Also proves the WP-Cron installer and units are unchanged.
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
S=infra/prod4gb/install-bcc-media-timer.sh
# Production reads the checksums pinned in the script: they must be those of the units in the repository.
pinned() { grep -m1 "^  $1=" $S | cut -d= -f2; }
[ "$(pinned SERVICE_SHA)" = "$(sha256sum infra/prod4gb/bakata-bcc-media.service | cut -d' ' -f1)" ] || { echo "FAIL: SERVICE_SHA does not match the service unit" >&2; exit 1; }
[ "$(pinned TIMER_SHA)" = "$(sha256sum infra/prod4gb/bakata-bcc-media.timer | cut -d' ' -f1)" ] || { echo "FAIL: TIMER_SHA does not match the timer unit" >&2; exit 1; }
git diff --quiet HEAD -- infra/prod4gb/bakata-bcc-media.service infra/prod4gb/bakata-bcc-media.timer \
  infra/prod4gb/install-wp-cron-timer.sh infra/prod4gb/bakata-wp-cron.service infra/prod4gb/bakata-wp-cron.timer \
  || { echo "FAIL: a frozen unit or the WP-Cron installer/units differ from HEAD" >&2; exit 1; }
IMG=bakata-bcc-secrets-rehearsal
docker image inspect "$IMG" >/dev/null 2>&1 || docker build -q -t "$IMG" - >/dev/null <<'DOCKERFILE'
FROM ubuntu:24.04
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq php-cli python3 openssl curl util-linux ca-certificates >/dev/null
DOCKERFILE
SRC="$(pwd)"
docker run --rm --hostname ip-test -v "$SRC/$S:/work/install-bcc-media-timer.sh:ro" \
  -v "$SRC/infra/prod4gb/bakata-bcc-media.service:/work/bakata-bcc-media.service:ro" \
  -v "$SRC/infra/prod4gb/bakata-bcc-media.timer:/work/bakata-bcc-media.timer:ro" \
  -v "$SRC/infra/prod4gb/bakata-wp-cron.service:/work/bakata-wp-cron.service:ro" \
  -v "$SRC/infra/prod4gb/bakata-wp-cron.timer:/work/bakata-wp-cron.timer:ro" \
  -v "$SRC/infra/prod4gb/install-wp-cron-timer.sh:/work/install-wp-cron-timer.sh:ro" \
  -v "$SRC/scripts/test-install-bcc-media-timer-inner.sh:/work/inner.sh:ro" "$IMG" bash /work/inner.sh
