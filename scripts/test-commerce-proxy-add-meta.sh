#!/usr/bin/env bash
# Rehearses infra/prod4gb/commerce-proxy-add-meta.sh: real images and checks,
# simulated service. Usage: scripts/test-commerce-proxy-add-meta.sh
set -uo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
base=$(mktemp -d); state=$(mktemp -d)
for f in Dockerfile gateway.py squid.conf unbound.conf; do git show "origin/main:services/commerce-proxy/$f" > "$base/$f"; done
docker build -q --pull=false -t bcc-rehearsal:old "$(cd "$base" && { pwd -W 2>/dev/null || pwd; })" >/dev/null || exit 1
old=$(docker image inspect -f '{{.Id}}' bcc-rehearsal:old)
export BCC_ENV_FILE=$state/service.env
reset(){ printf 'COMMERCE_IMAGE=%s\nCOMMERCE_SECRETS_DIR=/x\n' "$old" > "$BCC_ENV_FILE"; rm -f "$BCC_ENV_FILE.pre-meta"; BROKEN=0; }
running(){ sed -n 's/^COMMERCE_IMAGE=//p' "$BCC_ENV_FILE"; }
# The service is simulated: the "container" runs whatever the env file names.
docker(){ case "$1" in
  ps) echo fake ;;
  exec) echo '{"ok": true}' ;;
  inspect) if [ "$BROKEN" = 1 ] && [ "$(running)" != "$old" ]; then echo "unhealthy $(running)"; else echo "healthy $(running)"; fi ;;
  build) local a=("${@:1:$#-1}") d="${!#}"; command docker "${a[@]}" "$(cd "$d" && { pwd -W 2>/dev/null || pwd; })" ;;
  *) command docker "$@" ;;
esac; }
sudo(){ "$@"; }
systemctl(){ :; }
sleep(){ :; }
flock(){ :; }
source infra/prod4gb/commerce-proxy-add-meta.sh
fail(){ echo "FAIL: $1"; exit 1; }
has(){ grep -qF -- "$2" <<<"$1" || fail "expected '$2' in: $1"; }
reset; before=$(cat "$BCC_ENV_FILE")
has "$(metaproxy check)" "listo para aplicar"; [ "$before" = "$(cat "$BCC_ENV_FILE")" ] || fail "check changed env"; echo "ok check"
out=$(metaproxy apply) || fail "apply: $out"; has "$out" "Meta permitido"; [ "$(running)" != "$old" ] || fail "image not switched"
has "$(cat "$BCC_ENV_FILE")" "COMMERCE_SECRETS_DIR=/x"; echo "ok apply"
has "$(metaproxy check)" "YA esta permitido"; has "$(metaproxy apply)" "ya estaba"; echo "ok repeat"
has "$(metaproxy rollback)" "restaurada"; [ "$before" = "$(cat "$BCC_ENV_FILE")" ] || fail "rollback differs"; echo "ok rollback"
reset; BROKEN=1; out=$(metaproxy apply) && fail "unhealthy apply accepted"; has "$out" "volvi a la imagen anterior"; [ "$(running)" = "$old" ] || fail "not restored"; echo "ok unhealthy restores"
reset; has "$(metaproxy rollback)" "no hay copia"; has "$(metaproxy nope)" "usa: metaproxy"; echo "ok refusals"
command docker rmi bcc-rehearsal:old bakata-commerce-proxy:pre-meta bakata-commerce-proxy:meta >/dev/null 2>&1
echo ALL-OK
