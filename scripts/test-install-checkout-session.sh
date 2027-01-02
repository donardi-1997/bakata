#!/bin/bash
# Rehearsal of infra/prod4gb/install-checkout-session-redirect.sh with the real sales vhost in an Ubuntu 24.04
# nginx 1.24 container, offline. The image must already be local. Usage: scripts/test-install-checkout-session.sh
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
IMG=${BAKATA_NGINX_IMAGE:-bkos-host:1}
SRC=$(pwd -W 2>/dev/null || pwd)
docker run --rm --network=none --pull=never --hostname ip-test --add-host bakata.store:127.0.0.1 --entrypoint bash \
  -v "$SRC/infra:/work/infra:ro" -v "$SRC/scripts/test-install-checkout-session.inner.sh:/work/inner.sh:ro" \
  "$IMG" /work/inner.sh
