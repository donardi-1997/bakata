#!/bin/bash
# Open, sell, update or close the public store on bakata-prod-4gb. A failed check goes back to the version it found, or closes.
# Usage: showcase.sh abrir|vender|cerrar   (Spanish output: the owner runs it and pastes it back)
#   abrir   showcase: people see products and cannot buy (from sales mode it stops the selling)
#   vender  sales: a guest can buy with cash on delivery or Mercado Pago, and nothing else changes
#   cerrar  "Proximamente", from either mode. Closing never opens anything.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
OPEN=$HERE/bakata-prod-showcase.conf
SALES=$HERE/bakata-prod-sales.conf
CLOSED=$HERE/bakata-prod-mvp-admin-https.conf
# Showcase versions that may be installed and can be updated in place, by sha256.
EARLIER="98aa36f2e3f6b8c47be058f7a0e907190e8be1b070fc0d83238e9a8352521a05"
SITE=/etc/nginx/sites-enabled/bakata-prod-mvp-admin-https.conf
IP=${BAKATA_PUBLIC_IP:-172.26.7.217}
stop() { echo "DETENIDO: $1. No cambie nada."; exit 2; }
public() { curl -sk -m 40 --resolve "bakata.store:443:$IP" "$@"; }
# code PATH; code POST:PATH for a POST with an empty form; code LOC:PATH for where a redirect points (nothing is followed).
code() {
  case "$1" in
    LOC:*) public -o /dev/null -w '%{redirect_url}' "https://bakata.store${1#LOC:}" ;;
    POST:*) public -o /dev/null -w '%{http_code}' -X POST -d x=1 "https://bakata.store${1#POST:}" ;;
    *) public -o /dev/null -w '%{http_code}' "https://bakata.store$1" ;;
  esac
}
inside() { curl -s -m 40 -H 'Host: bakata.store' -H 'X-Forwarded-Proto: https' "$@"; }
problems() {
  local row bad=""
  for row in "$@"; do
    [ "$(code "${row%=*}")" = "${row##*=}" ] || bad="$bad ${row%=*}"
  done
  echo "$bad"
}
# Closed in every mode. WordPress itself answers 403: the guard is working.
SHARED="/wp-login.php=200 /wp-json/=403 /wp-admin/admin-ajax.php?action=importar=403"
# Closed in showcase and sales, with the guard and nginx each doing their part.
LOCKED="/xmlrpc.php=404 /wp-cron.php=404 /wp-content/uploads/=404 /wp-content/uploads/bakata-dropi/dropi-1-x.jpg=404 /?rest_route=/wp/v2/users=404 /?wc-ajax=checkout=404 /?author=1=404"
rank() { case "$1" in closed) echo 0 ;; showcase) echo 1 ;; sales) echo 2 ;; esac; }
file_of() { case "$1" in closed) echo "$CLOSED" ;; showcase) echo "$OPEN" ;; sales) echo "$SALES" ;; esac; }
mode_of() { local m; for m in closed showcase sales; do cmp -s "$1" "$(file_of $m)" && { echo $m; return; }; done; }

[ "$(id -u)" = 0 ] || stop "hace falta root"
case "${1:-}" in
  abrir) WANT=showcase ;;
  vender) WANT=sales ;;
  cerrar) WANT=closed ;;
  *) stop "usar abrir, vender o cerrar" ;;
esac
TO=$(file_of $WANT)
exec 9>/run/bakata-showcase.lock; flock -n 9 || stop "ya hay otra ejecucion en curso"
LOADED=$(nginx -T 2>/dev/null) || stop "nginx no acepta su configuracion actual"
grep -qxF "# configuration file $SITE:" <<< "$LOADED" || stop "nginx no usa $SITE"
HAVE=$(mode_of "$SITE")
BEFORE=$CLOSED
if [ "$HAVE" = "$WANT" ]; then echo "La configuracion ya estaba puesta."; BEFORE=$TO
elif [ -n "$HAVE" ]; then BEFORE=$(file_of $HAVE)
elif grep -qwF "$(sha256sum < "$SITE" | cut -d" " -f1)" <<< "$EARLIER"; then
  echo "Hay una version anterior de la vitrina: la actualizo."
  [ "$WANT" = closed ] || { BEFORE=/root/bakata-vitrina-anterior.conf; install -m 600 "$SITE" "$BEFORE" || stop "no pude guardar la version anterior"; }
else
  FROM=$CLOSED; [ "$WANT" = closed ] && FROM=$OPEN
  echo "La configuracion del servidor ($SITE) no es la del repositorio:"; diff "$FROM" "$SITE" | head -60; stop "hay que revisar esas diferencias"
fi
# The state to go back to. Never one that is more open than what was asked: abrir from sales goes back to closed.
if [ -n "$HAVE" ] && [ "$HAVE" != "$WANT" ] && [ "$(rank $HAVE)" -gt "$(rank $WANT)" ]; then BEFORE=$CLOSED; BEFORE_MODE=closed
elif [ "$BEFORE" = "$CLOSED" ]; then BEFORE_MODE=closed
elif [ "$BEFORE" = "$OPEN" ]; then BEFORE_MODE=showcase
elif [ "$BEFORE" = "$SALES" ]; then BEFORE_MODE=sales
else BEFORE_MODE=showcase; fi
# Before changing anything, what has to be true of the running store.
if [ $WANT != closed ]; then
  [ "$(inside -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/wp-json/)" = 403 ] || stop "el candado del admin no esta funcionando"
  inside http://127.0.0.1:8080/ | grep -q 'bk-hero' || stop "WordPress no esta entregando el home nuevo"
fi
if [ $WANT = sales ]; then
  # Only the guard of this release answers a request that carries the sales signal with its own refusal.
  [ "$(inside -H 'Forwarded: bakata-sales=open-v1' http://127.0.0.1:8080/wp-json/wc/store/v1/cart | grep -c bakata_sales_route_closed)" = 1 ] || stop "el candado instalado no es el de ventas: instalar primero bakata-mvp-admin-guard.php de esta version"
  [ "$(inside -o /dev/null -w '%{http_code}' -H 'Forwarded: bakata-sales=open-v1' 'http://127.0.0.1:8080/wp-admin/admin-ajax.php?action=importar')" = 403 ] || stop "el candado del admin no cierra Dropify en modo ventas"
fi
showing_home() { public https://bakata.store/ | grep -q 'bk-hero'; }
# What the public sees now, in the words of the messages.
seen_now() {
  if ! showing_home; then echo Proximamente
  elif [ "$(code /cart/)" = 200 ]; then echo "la tienda con compra abierta"
  else echo "el home"; fi
}
restore() {
  trap '' HUP INT TERM
  local want="el home" seen warn=", AVISAR YA"
  [ "$BEFORE_MODE" = closed ] && want=Proximamente
  [ "$BEFORE_MODE" = sales ] && want="la tienda con compra abierta"
  install -m 644 -o root -g root "$BEFORE" "$SITE" && nginx -t 2>/dev/null && systemctl reload nginx && warn=""; sleep 4
  seen=$(seen_now)
  [ "$seen" = "$want" ] || warn=", AVISAR YA"
  echo "NO ALCANZO: $1. El publico tiene que ver $want y ve $seen$warn."; exit 1
}
# A lost connection or Ctrl+C goes back, never half changed. Closing never opens again.
[ $WANT = closed ] && trap '' HUP INT TERM || trap 'restore "se corto la ejecucion"' HUP INT TERM
install -m 644 -o root -g root "$TO" "$SITE"
nginx -t 2>&1 | grep -q 'test is successful' || restore "nginx no acepta la configuracion"
systemctl reload nginx || restore "nginx no recargo"
sleep 3
if [ $WANT = closed ]; then  # Never opens the store again, whatever the checks say.
  showing_home && { echo "ATENCION: la portada todavia muestra el home. Avisar ya."; exit 1; }
  BAD=$(problems $SHARED /=200 /shop/=503 /cart/=503 /checkout/=503)
  [ "$(code /)" = 200 ] || { echo "Puse la configuracion cerrada, pero la portada no responde. Avisar."; exit 1; }
  # The closed file stays installed whatever the checks say; a failed check only makes the command fail.
  if [ -n "$BAD" ]; then echo "TIENDA CERRADA, pero no responde como debe. Revisar:$BAD"; exit 1; fi
  echo "TIENDA CERRADA: vuelve a decir Proximamente"
  exit 0
fi
showing_home || restore "la portada no muestra el home"
if [ $WANT = showcase ]; then
  BAD=$(problems $SHARED /shop/=200 /cart/=302 /checkout/=302 /my-account/=302 $LOCKED)
else
  # Open: the pages (an empty cart sends the checkout back to the cart). Closed: the account, paying an existing order, every other route and method.
  BAD=$(problems $SHARED /shop/=200 /cart/=200 LOC:/checkout/=https://bakata.store/cart/ /my-account/=302 /checkout/order-pay/1/=302 $LOCKED \
    '/?wc-api=WC_Gateway_Paypal=404' /wc-api/WC_Gateway_Paypal/=404 '/?add-to-cart=1=404' '/cart/?wc-ajax=get_refreshed_fragments=404' \
    /wp-json/wp/v2/users=403 /wp-json/wc/store/v1/cart=403 /wp-json/wc/store/v1/products=403 /wp-json/WC/store/v1/cart=404 \
    POST:/wp-json/wp/v2/users=403 POST:/wp-json/wc/store/v1/cart/add-item=403 POST:/wp-json/dropify/v1/import=403 \
    'POST:/wp-admin/admin-ajax.php?action=importar=403' 'POST:/cart/?add-to-cart=1=404' POST:/shop/=403 POST:/my-account/=302)
fi
# A picture that does not exist gets the page of the store, not the refusal of nginx.
public https://bakata.store/wp-content/uploads/no-existe.png | grep -q bk- || BAD="$BAD fotos"
[ -z "$BAD" ] || restore "no responden como deben:$BAD"
if [ $WANT = sales ]; then echo "TIENDA VENDIENDO: https://bakata.store (compra abierta: pago contra entrega y Mercado Pago)"
else echo "TIENDA A LA VISTA: https://bakata.store"; fi
