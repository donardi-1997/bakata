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
reset(){ printf 'COMMERCE_IMAGE=%s\nCOMMERCE_SECRETS_DIR=/x\n' "$old" > "$BCC_ENV_FILE"; rm -f "$BCC_ENV_FILE.pre-meta"; BROKEN=0; DOWN=0; : > "$state/restarts"; echo "$old" > "$state/running"; }
configured(){ sed -n 's/^COMMERCE_IMAGE=//p' "$BCC_ENV_FILE"; }
running(){ cat "$state/running"; }
# The service is simulated: only a restart moves the "container" to the configured image.
docker(){ case "$1" in
  tag) if [ "${FAIL_TAG:-0}" = 1 ]; then return 47; fi; command docker "$@" ;;
  image) if [ "${MISSING_OLD:-0}" = 1 ] && [ "${!#}" = "$old" ]; then return 48; fi; command docker "$@" ;;
  ps) echo fake ;;
  exec) echo '{"ok": true}' ;;
  inspect) if [ "$DOWN" = 1 ]; then echo "exited $(running)"; elif [ "$BROKEN" = 1 ] && [ "$(running)" != "$old" ]; then echo "unhealthy $(running)"; else echo "healthy $(running)"; fi ;;
  build) local a=("${@:1:$#-1}") d="${!#}"; command docker "${a[@]}" "$(cd "$d" && { pwd -W 2>/dev/null || pwd; })" ;;
  *) command docker "$@" ;;
esac; }
sudo(){ "$@"; }
cp(){
  if [ "${FAIL_BACKUP:-0}" = 1 ]; then return 47; fi
  command cp "$@"
}
systemctl(){ configured > "$state/running"; configured >> "$state/restarts"; }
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
reset; metaproxy apply >/dev/null; DOWN=1
has "$(metaproxy check)" "no esta sano"; has "$(metaproxy apply)" "no esta sano"; DOWN=0; echo "ok stopped proxy is not reported ready"
sed -i 's|^COMMERCE_SECRETS_DIR=.*|COMMERCE_SECRETS_DIR=/rotated|' "$BCC_ENV_FILE"
sed -i 's|^COMMERCE_IMAGE=.*|COMMERCE_IMAGE=sha256:removed|' "$BCC_ENV_FILE"
has "$(metaproxy rollback)" "restaurada"; [ "$(running)" = "$old" ] || fail "rollback with removed image"
has "$(cat "$BCC_ENV_FILE")" "COMMERCE_SECRETS_DIR=/rotated"; echo "ok rollback keeps settings, needs no new image"
reset; has "$(metaproxy rollback)" "no hay copia"; has "$(metaproxy nope)" "usa: metaproxy"; echo "ok refusals"
test_backup_failure() (
  reset
  before=$(sha256sum < "$BCC_ENV_FILE")
  if out=$(FAIL_BACKUP=1 metaproxy apply 2>"$state/stderr"); then
    fail "apply succeeded without a rollback backup: $out"
  else
    [ "$?" = 1 ] || fail "unexpected backup failure exit"
  fi
  [ "$out" = 'ALTO: no se pudo guardar la copia anterior. No se cambio nada.' ] || fail "backup diagnostic: $out"
  [ ! -s "$state/stderr" ] || fail "unexpected stderr on backup failure"
  [ "$(sha256sum < "$BCC_ENV_FILE")" = "$before" ] || fail "failed backup changed env"
  [ "$(running)" = "$old" ] || fail "failed backup switched image"
  echo 'ok fail closed without backup'
)
test_missing_image_line() (
  reset
  metaproxy apply >/dev/null || fail "setup apply"
  printf 'COMMERCE_SECRETS_DIR=/rotated\n' > "$BCC_ENV_FILE"
  out=$(metaproxy rollback 2>"$state/stderr") || fail "rollback without image line: $out"
  [ "$out" = 'ESTADO: imagen anterior restaurada y proxy sano.' ] || fail "rollback diagnostic: $out"
  [ ! -s "$state/stderr" ] || fail "unexpected stderr on rollback"
  [ "$(configured)" = "$old" ] && [ "$(running)" = "$old" ] || fail "old image was not restored"
  printf 'COMMERCE_SECRETS_DIR=/rotated\nCOMMERCE_IMAGE=%s\n' "$old" | cmp -s - "$BCC_ENV_FILE" || fail "rollback changed unrelated settings"
  echo 'ok rollback restores missing image setting'
)
test_base_tag_failure() (
  reset
  # Simulate a lingering tag pointing at a different image when the tag command fails.
  stale=$(command docker image inspect -f '{{.Id}}' bakata-commerce-proxy:meta) || fail 'missing stale image fixture'
  [ "$stale" != "$old" ] || fail 'stale image fixture is not distinct'
  command docker tag "$stale" bakata-commerce-proxy:pre-meta || fail 'setup stale tag'
  before=$(sha256sum < "$BCC_ENV_FILE")
  if out=$(FAIL_TAG=1 metaproxy apply 2>"$state/stderr"); then
    fail "apply accepted a stale base: $out"
  else
    [ "$?" = 1 ] || fail 'unexpected tag failure exit'
  fi
  [ "$out" = 'ALTO: no se pudo fijar la imagen base. No se cambio nada.' ] || fail "base tag diagnostic: $out"
  [ ! -s "$state/stderr" ] || fail 'unexpected stderr on base tag failure'
  [ "$(sha256sum < "$BCC_ENV_FILE")" = "$before" ] && [ ! -e "$BCC_ENV_FILE.pre-meta" ] || fail 'tag failure changed configuration'
  [ ! -s "$state/restarts" ] && [ "$(running)" = "$old" ] || fail 'tag failure restarted service'
  echo 'ok apply refuses failed tag with stale base'
)
test_pruned_rollback_image() (
  reset
  metaproxy apply >/dev/null || fail 'setup apply'
  before=$(sha256sum < "$BCC_ENV_FILE")
  backup_before=$(sha256sum < "$BCC_ENV_FILE.pre-meta")
  updated=$(running)
  : > "$state/restarts"
  if out=$(MISSING_OLD=1 metaproxy rollback 2>"$state/stderr"); then
    fail "rollback accepted a missing image: $out"
  else
    [ "$?" = 1 ] || fail 'unexpected missing image exit'
  fi
  [ "$out" = 'ALTO: la imagen anterior no esta disponible. No se cambio nada.' ] || fail "missing image diagnostic: $out"
  [ ! -s "$state/stderr" ] || fail 'unexpected stderr on missing image'
  [ "$(sha256sum < "$BCC_ENV_FILE")" = "$before" ] || fail 'missing image changed configuration'
  [ "$(sha256sum < "$BCC_ENV_FILE.pre-meta")" = "$backup_before" ] || fail 'missing image changed backup'
  [ ! -s "$state/restarts" ] && [ "$(running)" = "$updated" ] || fail 'missing image restarted service'
  echo 'ok rollback refuses pruned image without stopping the proxy'
)
rc=0
test_backup_failure || rc=1
test_missing_image_line || rc=1
test_base_tag_failure || rc=1
test_pruned_rollback_image || rc=1
command docker rmi bcc-rehearsal:old bakata-commerce-proxy:pre-meta bakata-commerce-proxy:meta >/dev/null 2>&1
[ "$rc" = 0 ] || exit "$rc"
echo ALL-OK
