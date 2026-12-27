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
git show "${OLD_GUARD_REF:-origin/main}:infra/nginx/prelaunch/bakata-mvp-admin-guard.php" > "$TMP/old.php"
cp infra/nginx/prelaunch/bakata-mvp-admin-guard.php "$TMP/new.php"
docker run --rm --hostname ip-test -v "$SRC/infra/prod4gb/install-webhook-guard.sh:/work/install-webhook-guard.sh:ro" \
  -v "$TMP/old.php:/work/old.php:ro" -v "$TMP/new.php:/work/new.php:ro" -v "$SRC/scripts/test-install-webhook-guard.inner.sh:/work/inner.sh:ro" "$IMG" bash /work/inner.sh
