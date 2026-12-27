#!/bin/bash
# Rehearsal of infra/prod4gb/set-bcc-secrets.sh in a container with the same tools as the host.
# It never touches a real wp-config.php: docker and curl are shims that can be told to fail.
# Usage: scripts/test-set-bcc-secrets.sh   (needs Docker)
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
IMG=bakata-bcc-secrets-rehearsal
docker build -q -t "$IMG" - >/dev/null <<'DOCKERFILE'
FROM ubuntu:24.04
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq php-cli python3 openssl curl util-linux ca-certificates >/dev/null
DOCKERFILE
SRC="$(pwd)"
docker run --rm --hostname ip-test \
  -v "$SRC/infra/prod4gb/set-bcc-secrets.sh:/work/set-bcc-secrets.sh:ro" \
  -v "$SRC/scripts/test-set-bcc-secrets.inner.sh:/work/inner.sh:ro" \
  "$IMG" bash /work/inner.sh
