#!/bin/bash
# Rehearsal of infra/prod4gb/install-webhook-guard.sh in a container: real old and new guard, failing docker/curl shims.
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
IMG=bakata-bcc-secrets-rehearsal
docker image inspect "$IMG" >/dev/null 2>&1 || docker build -q -t "$IMG" - >/dev/null <<'DOCKERFILE'
FROM ubuntu:24.04
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq php-cli python3 openssl curl util-linux ca-certificates >/dev/null
DOCKERFILE
SRC="$(pwd)"
TMP="$SRC/.rehearsal-guard-$$"; mkdir -p "$TMP"; trap 'rm -rf "$TMP"' EXIT
# The guard that runs in production today is a fixture; main no longer holds it. Both pins must match the files.
OLD=scripts/fixtures/bakata-mvp-admin-guard.pre-webhook.php
NEW=infra/nginx/prelaunch/bakata-mvp-admin-guard.php
pinned() { grep -m1 "^  $1=" infra/prod4gb/install-webhook-guard.sh | cut -d= -f2; }
[ "$(pinned OLD_SHA)" = "$(sha256sum $OLD | cut -d' ' -f1)" ] || { echo "FAIL: OLD_SHA does not match $OLD" >&2; exit 1; }
[ "$(pinned NEW_SHA)" = "$(sha256sum $NEW | cut -d' ' -f1)" ] || { echo "FAIL: NEW_SHA does not match $NEW" >&2; exit 1; }
cp $OLD "$TMP/old.php"
cp infra/nginx/prelaunch/bakata-mvp-admin-guard.php "$TMP/new.php"
docker run --rm --hostname ip-test -v "$SRC/infra/prod4gb/install-webhook-guard.sh:/work/install-webhook-guard.sh:ro" \
  -v "$TMP/old.php:/work/old.php:ro" -v "$TMP/new.php:/work/new.php:ro" -v "$SRC/scripts/test-install-webhook-guard.inner.sh:/work/inner.sh:ro" "$IMG" bash /work/inner.sh
