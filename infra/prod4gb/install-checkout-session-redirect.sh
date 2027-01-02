#!/bin/bash
# Make the buy link of the assistant end on a working checkout: nginx sends /checkout/?session=<token> on to /checkout/.
# PROD host only. Idempotent, backed up, and it restores the previous file if a check fails or the run is cut.
# Usage: install-checkout-session-redirect.sh [--check|--apply|--verify|--rollback]
#
# The new bakata-prod-sales.conf travels next to this script. It replaces only the exact version this script expects.
#   --check     changes nothing: which version is installed and what --apply would do
#   --apply     backs up, installs, validates, reloads and checks from the host; any failure restores the old file
#   --verify    changes nothing: runs the checks against the running store
#   --rollback  puts the backup back, only while the installed file is the one this script installed
set -euo pipefail
set +x

if [ "${BCC_REHEARSAL:-}" = 1 ]; then
  : "${HOST:?}" "${SITE:?}" "${STATE:?}" "${LOCK:?}" "${SHOWCASE_LOCK:?}"
else
  HOST=ip-172-26-7-217
  SITE=/etc/nginx/sites-enabled/bakata-prod-mvp-admin-https.conf
  STATE=/var/lib/bakata/status
  LOCK=/run/lock/bakata-candidate-ops.lock
  SHOWCASE_LOCK=/run/bakata-showcase.lock
fi
OLD_SHA=038ed57f9c816aa36f69b0286aab3677919599f0ec7b83868bf9bdcb0479550c
NEW_SHA=52e9dd2f827d46b093d20672c205fa1746f9e0e6f6ec0f5ac24c5c2b6a0ba2d2
HERE=$(cd "$(dirname "$0")" && pwd)
NEW=$HERE/bakata-prod-sales.conf
MODE=${1:---check}
usage() { echo "usage: $0 [--check|--apply|--verify|--rollback]" >&2; exit 2; }
case "$MODE" in --check|--apply|--verify|--rollback) ;; *) usage ;; esac
[ $# -le 1 ] || usage
stop() { echo "DETENIDO: $1. No cambie nada."; exit 2; }

[ "$(hostname -s)" = "$HOST" ] || stop "este no es el servidor esperado"
[ "$(id -u)" = 0 ] || stop "hace falta root"
[ -f "$SITE" ] || stop "no existe $SITE"
LOADED=$(nginx -T 2>/dev/null) || stop "nginx no acepta su configuracion actual"
grep -qxF "# configuration file $SITE:" <<<"$LOADED" || stop "nginx no usa $SITE"
# sites-enabled may hold a link: the file behind it is the one to change.
TARGET=$(readlink -f "$SITE")
sha() { sha256sum -- "$1" | cut -d' ' -f1; }

# code METHOD PATH: status and, for a redirect, where it points. Nothing is followed.
code() { curl -sk -m 30 -o /dev/null -X "$1" -w '%{http_code} %{redirect_url}' --resolve bakata.store:443:127.0.0.1 "https://bakata.store$2" 2>/dev/null || true; }
# Prints what does not answer as it should; nothing when all is well.
problems() {
  local row method path want bad=""
  for row in 'GET|/checkout/?session=aaa.bbb-ccc_ddd|302 https://bakata.store/checkout/' \
    'GET|/checkout/?session=aaa&x=1|404 ' 'GET|/checkout/?x=1|404 ' 'GET|/checkout/?session=|404 ' \
    'GET|/checkout/?session=a%20b|404 ' 'POST|/checkout/?session=aaa.bbb.ccc|403 '; do
    IFS='|' read -r method path want <<<"$row"
    [ "$(code "$method" "$path")" = "$want" ] || bad="$bad $method:$path"
  done
  # The clean page answers as WordPress does (an empty cart goes back to the cart), and the rest of the store is up.
  case "$(code GET /checkout/)" in '302 https://bakata.store/cart/'|'200 ') ;; *) bad="$bad /checkout/" ;; esac
  for path in /wp-login.php /shop/ /cart/; do [ "$(code GET "$path")" = '200 ' ] || bad="$bad $path"; done
  echo "$bad"
}

if [ "$MODE" = --check ]; then
  have=$(sha "$TARGET")
  echo "instalado: $have"
  case "$have" in
    "$NEW_SHA") echo "ESTADO: ya aplicado. No se cambio nada." ;;
    "$OLD_SHA") echo "ESTADO: version esperada; --apply la reemplazaria. No se cambio nada." ;;
    *) echo "ESTADO: version INESPERADA; --apply se detendria. No se cambio nada."; exit 1 ;;
  esac
  exit 0
fi
if [ "$MODE" = --verify ]; then
  bad=$(problems)
  [ -z "$bad" ] || { echo "ESTADO: NO responden como deben:$bad"; exit 1; }
  echo "ESTADO: verificado: el enlace de compra llega al pago y los demas argumentos siguen cerrados."
  exit 0
fi

# The same locks as the other host steps and as showcase.sh, which writes this very file.
exec 9>>"$LOCK" 8>>"$SHOWCASE_LOCK" || stop "no pude abrir el candado"
flock -n -x 9 && flock -n -x 8 || stop "ya hay otra operacion en curso"
HAVE=$(sha "$TARGET")
TMP=; CHANGED=0; BK=
# put FILE: same owner and mode as the installed one, swapped in one move. The temporary file stays out of the
# folders nginx reads.
put() {
  TMP=$(mktemp "$(dirname "$(dirname "$TARGET")")/.bakata-checkout.XXXXXX") &&
  cat -- "$1" >"$TMP" && chown --reference="$TARGET" "$TMP" && chmod --reference="$TARGET" "$TMP" &&
  mv -f -- "$TMP" "$TARGET" && TMP=
}
reload() { nginx -t >/dev/null 2>&1 && systemctl reload nginx; }
restore() {
  CHANGED=0
  if put "$BK" && reload; then echo "ALTO: no se aplico; quedo la configuracion anterior." >&2
  else echo "ALTO: no pude restaurar del todo. Copia en $BK. AVISAR YA." >&2; fi
}
cleanup() {
  trap '' HUP INT TERM
  [ -z "$TMP" ] || rm -f -- "$TMP"
  [ "$CHANGED" != 1 ] || restore
}
trap cleanup EXIT; trap 'exit 130' HUP INT TERM
fail() { echo "$1" >&2; exit 1; }

if [ "$MODE" = --rollback ]; then
  BK=$STATE/sales.pre-checkout-session.conf
  done_msg="ESTADO: configuracion anterior puesta; /checkout/ con argumentos vuelve a dar 404."
  if [ "$HAVE" = "$OLD_SHA" ]; then
    # The old file may be on disk while nginx still serves the redirect, after a rollback whose reload failed.
    done_msg="ESTADO: no estaba aplicado en disco; recargue nginx y /checkout/ con argumentos da 404."
  else
    [ "$HAVE" = "$NEW_SHA" ] || stop "la configuracion instalada no es la que puso este paso"
    [ -f "$BK" ] && [ "$(sha "$BK")" = "$OLD_SHA" ] || stop "no hay copia anterior valida en $BK"
    put "$BK" || fail "ALTO: no pude volver atras. Copia en $BK. AVISAR YA."
  fi
  reload || fail "ALTO: nginx no recargo; puede seguir redirigiendo. Repetir --rollback. AVISAR YA."
  sleep 3
  [ "$(code GET '/checkout/?session=aaa.bbb')" = '404 ' ] || fail "ALTO: /checkout/ con argumentos no da 404. AVISAR YA."
  [ "$(code GET /wp-login.php)" = '200 ' ] || fail "Volvi a la configuracion anterior, pero el acceso no responde. AVISAR YA."
  echo "$done_msg"
  exit 0
fi

if [ "$HAVE" = "$NEW_SHA" ]; then
  bad=$(problems)
  [ -z "$bad" ] || fail "ESTADO: ya estaba aplicado, pero NO responden como deben:$bad. No cambie nada; avisar."
  echo "ESTADO: ya estaba aplicado; las comprobaciones pasaron de nuevo."
  exit 0
fi
[ "$HAVE" = "$OLD_SHA" ] || stop "la configuracion instalada no es la esperada ($HAVE)"
[ -f "$NEW" ] && [ "$(sha "$NEW")" = "$NEW_SHA" ] || stop "el archivo nuevo no es el esperado"
[ "$(code GET /wp-login.php)" = '200 ' ] || stop "el acceso no responde antes de empezar"
install -d -m 700 "$STATE"
BK=$STATE/sales.pre-checkout-session.conf
install -m 600 -- "$TARGET" "$BK"
[ "$(sha "$BK")" = "$OLD_SHA" ] || stop "no pude guardar la copia"
CHANGED=1
put "$NEW" || fail "no pude escribir la configuracion"
nginx -t >/dev/null 2>&1 || fail "nginx no acepta la configuracion nueva"
systemctl reload nginx || fail "nginx no recargo"
sleep 3
bad=$(problems)
[ -z "$bad" ] || fail "no responden como deben:$bad"
CHANGED=0
echo "ESTADO: aplicado: el enlace de compra llega al pago; lo demas sigue igual. Para volver atras: --rollback"
