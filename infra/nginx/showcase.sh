#!/bin/bash
# Open, update or close the public showcase on bakata-prod-4gb. A failed check goes back to the version it found, or closes.
# Usage: showcase.sh abrir|cerrar   (Spanish output: the owner runs it and pastes it back)
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
OPEN=$HERE/bakata-prod-showcase.conf
CLOSED=$HERE/bakata-prod-mvp-admin-https.conf
# Showcase versions that may be installed and can be updated in place, by sha256.
EARLIER="98aa36f2e3f6b8c47be058f7a0e907190e8be1b070fc0d83238e9a8352521a05"
SITE=/etc/nginx/sites-enabled/bakata-prod-mvp-admin-https.conf
IP=${BAKATA_PUBLIC_IP:-172.26.7.217}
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
BEFORE=$CLOSED
case "${1:-}" in abrir) TO=$OPEN; FROM=$CLOSED ;; cerrar) TO=$CLOSED; FROM=$OPEN ;; *) stop "usar abrir o cerrar" ;; esac
exec 9>/run/bakata-showcase.lock; flock -n 9 || stop "ya hay otra ejecucion en curso"
LOADED=$(nginx -T 2>/dev/null) || stop "nginx no acepta su configuracion actual"
grep -qxF "# configuration file $SITE:" <<< "$LOADED" || stop "nginx no usa $SITE"
if cmp -s "$SITE" "$TO"; then echo "La configuracion ya estaba puesta."
elif cmp -s "$SITE" "$FROM"; then :
elif grep -qwF "$(sha256sum < "$SITE" | cut -d" " -f1)" <<< "$EARLIER"; then
  echo "Hay una version anterior de la vitrina: la actualizo."
  [ "$1" = cerrar ] || { BEFORE=/root/bakata-vitrina-anterior.conf; install -m 600 "$SITE" "$BEFORE" || stop "no pude guardar la version anterior"; }
else echo "La configuracion del servidor ($SITE) no es la del repositorio:"; diff "$FROM" "$SITE" | head -60; stop "hay que revisar esas diferencias"; fi
if [ "$1" = abrir ]; then
  [ "$(inside -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/wp-json/)" = 403 ] || stop "el candado del admin no esta funcionando"
  inside http://127.0.0.1:8080/ | grep -q 'bk-hero' || stop "WordPress no esta entregando el home nuevo"
fi
restore() {
  trap '' HUP INT TERM
  local want="el home" seen=Proximamente warn=", AVISAR YA"
  [ "$BEFORE" = "$CLOSED" ] && want=Proximamente
  install -m 644 -o root -g root "$BEFORE" "$SITE" && nginx -t 2>/dev/null && systemctl reload nginx && warn=""; sleep 4
  showing_home && seen="el home"
  [ "$seen" = "$want" ] || warn=", AVISAR YA"
  echo "NO ALCANZO: $1. El publico tiene que ver $want y ve $seen$warn."; exit 1
}
showing_home() { public https://bakata.store/ | grep -q 'bk-hero'; }
# A lost connection or Ctrl+C goes back, never half changed. Closing never opens again.
[ "$1" = cerrar ] && trap '' HUP INT TERM || trap 'restore "se corto la ejecucion"' HUP INT TERM
install -m 644 -o root -g root "$TO" "$SITE"
nginx -t 2>&1 | grep -q 'test is successful' || restore "nginx no acepta la configuracion"
systemctl reload nginx || restore "nginx no recargo"
sleep 3
if [ "$1" = cerrar ]; then  # Never opens the store again, whatever the checks say.
  showing_home && { echo "ATENCION: la portada todavia muestra el home. Avisar ya."; exit 1; }
  BAD=$(problems $SHARED /=200 /shop/=503)
  [ "$(code /)" = 200 ] || { echo "Puse la configuracion cerrada, pero la portada no responde. Avisar."; exit 1; }
  echo "TIENDA CERRADA: vuelve a decir Proximamente"
  [ -z "$BAD" ] || echo "Ademas, revisar:$BAD"
  exit 0
fi
showing_home || restore "la portada no muestra el home"
BAD=$(problems $SHARED /shop/=200 /cart/=302 /checkout/=302 /my-account/=302 /xmlrpc.php=404 /wp-cron.php=404 \
  /wp-content/uploads/=404 /wp-content/uploads/bakata-dropi/dropi-1-x.jpg=404 \
  '/?rest_route=/wp/v2/users=404' '/?wc-ajax=checkout=404' '/?author=1=404')
# A picture that does not exist gets the page of the store, not the refusal of nginx.
public https://bakata.store/wp-content/uploads/no-existe.png | grep -q bk- || BAD="$BAD fotos"
[ -z "$BAD" ] || restore "no responden como deben:$BAD"
echo "TIENDA A LA VISTA: https://bakata.store"
