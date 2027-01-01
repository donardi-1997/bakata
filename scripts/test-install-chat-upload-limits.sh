#!/bin/bash
# Rehearsal of infra/prod4gb/install-chat-upload-limits.sh in the production WordPress image (same Apache and PHP),
# offline, with failing docker/curl shims. Usage: scripts/test-install-chat-upload-limits.sh
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
IMG=$(sed -n 's/^WP_IMAGE = "\(.*\)"$/\1/p' scripts/bakata_prod_upstream.py)
[ -n "$IMG" ] || { echo "FAIL: production image not found" >&2; exit 1; }
SRC=$(pwd -W 2>/dev/null || pwd)
docker run --rm --network=none --pull=never --hostname ip-test --entrypoint bash \
  -v "$SRC/infra/prod4gb:/work/infra:ro" -v "$SRC/scripts/test-install-chat-upload-limits.inner.sh:/work/inner.sh:ro" \
  "$IMG" /work/inner.sh
