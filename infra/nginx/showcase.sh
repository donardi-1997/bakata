#!/bin/bash
# Open or close the public showcase on bakata-prod-4gb. Any failed check restores the previous vhost.
# Usage: showcase.sh abrir|cerrar   (Spanish output: the owner runs it and pastes it back)
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
OPEN=$HERE/bakata-prod-showcase.conf
CLOSED=$HERE/bakata-prod-mvp-admin.conf
IP=${BAKATA_PUBLIC_IP:-172.26.7.217}
KEEP=/root/bakata-vitrina
stop() { echo "DETENIDO: $1. No cambie nada."; exit 2; }
public() { curl -sk -m 40 --resolve "bakata.store:443:$IP" "$@"; }
code() { public -o /dev/null -w '%{http_code}' "https://bakata.store$1"; }
inside() { curl -s -m 40 -H 'Host: bakata.store' -H 'X-Forwarded-Proto: https' "$@"; }
problems() {
  local row bad=""
  for row in "$@"; do
    [ "$(code "${row%=*}")" = "${row##*=}" ] || bad="$bad ${row%=*}"
  done
  echo "$bad"
}
# Closed in both states. WordPress itself answers 403: the guard is working.
SHARED="/wp-login.php=200 /wp-json/=403 /wp-admin/admin-ajax.php?action=importar=403"

[ "$(id -u)" = 0 ] || stop "hace falta root"
case "${1:-}" in abrir) TO=$OPEN; FROM=$CLOSED ;; cerrar) TO=$CLOSED; FROM=$OPEN ;; *) stop "usar abrir o cerrar" ;; esac
# Ask nginx which files it really loads: the site is usually a symlink, and its folder is not ours to guess.
LOADED=$(nginx -T 2>/dev/null) || stop "nginx no acepta su configuracion actual"
mapfile -t FOUND < <(awk '/^# configuration file /{f=$4; sub(/:$/, "", f)} !/^[ \t]*#/ && /(^|[ \t{;])server_name[ \t]+([^;]*[ \t])?bakata\.store[ \t;]/{print f}' <<< "$LOADED" \
  | xargs -r -n1 readlink -f | sort -u)
if [ "${#FOUND[@]}" != 1 ]; then
  echo "Archivos que carga nginx:"; grep -E '^# configuration file ' <<< "$LOADED"
  stop "esperaba bakata.store en un solo archivo y esta en ${#FOUND[@]}: ${FOUND[*]}"
fi
SITE=${FOUND[0]}
if cmp -s "$SITE" "$TO"; then echo "La configuracion ya estaba puesta."
elif cmp -s "$SITE" "$FROM"; then :
else echo "La configuracion del servidor ($SITE) no es la del repositorio:"; diff "$FROM" "$SITE" | head -60; stop "hay que revisar esas diferencias"; fi
if [ "$1" = abrir ]; then
  [ "$(inside -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/wp-json/)" = 403 ] || stop "el candado del admin no esta funcionando"
  inside http://127.0.0.1:8080/ | grep -q 'bk-hero' || stop "WordPress no esta entregando el home nuevo"
fi
install -d -m 700 "$KEEP"
install -m 600 "$SITE" "$KEEP/anterior.conf"
showing_home() { public https://bakata.store/ | grep -q 'bk-hero'; }
restore() {
  install -m 644 -o root -g root "$KEEP/anterior.conf" "$SITE"; nginx -t 2>/dev/null && systemctl reload nginx; sleep 4
  echo "NO ALCANZO: $1. Deje todo como estaba; el publico ve: $(showing_home && echo el home || echo Proximamente)."; exit 1
}
install -m 644 -o root -g root "$TO" "$SITE"
nginx -t 2>&1 | grep -q 'test is successful' || restore "nginx no acepta la configuracion"
systemctl reload nginx || restore "nginx no recargo"
sleep 3
if [ "$1" = cerrar ]; then  # Never opens the store again, whatever the checks say.
  showing_home && { echo "ATENCION: la portada todavia muestra el home. Avisar ya."; exit 1; }
  BAD=$(problems $SHARED /=200 /shop/=503)
  echo "TIENDA CERRADA: vuelve a decir Proximamente"
  [ -z "$BAD" ] || echo "Ademas, revisar:$BAD"
  exit 0
fi
showing_home || restore "la portada no muestra el home"
BAD=$(problems $SHARED /shop/=200 /cart/=302 /checkout/=302 /my-account/=302 /xmlrpc.php=404 /wp-cron.php=404 \
  /wp-content/uploads/=404 '/?rest_route=/wp/v2/users=404' '/?wc-ajax=checkout=404' '/?author=1=404')
[ -z "$BAD" ] || restore "no responden como deben:$BAD"
echo "TIENDA A LA VISTA: https://bakata.store"
