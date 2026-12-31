# Owner step: allow lookaside.fbsbx.com (WhatsApp media) in the running commerce
# proxy image. Needs the Meta step (commerce-proxy-add-meta.sh) already applied.
# Source it in the server shell, then: mediaproxy check | apply | rollback
mediaproxy()(
set -euo pipefail
env_file=${BCC_ENV_FILE:-/etc/bakata-commerce/service.env}
backup=$env_file.pre-media
old_g=4b19ea6ca56a561547676f809d33ae86be5523444ce44ddef2e588447dce7694
old_s=55dd8027dbcc62cc52e00d115f79752a5ac2c288fac7329d7d118eabc2f03765
new_g=4f83b373c8e0a74eb76e5d980255ab1cd692f0864a1947671e511744d129c67f
new_s=369917e6b910cc9e6d110be8322c6b28500e9182c1e6cb3a19ed9110be00e212
die(){ echo "ALTO: $*"; exit 1; }
image(){ sudo sed -n 's/^COMMERCE_IMAGE=//p' "$env_file"; }
sum_in(){ sudo docker run --rm --network none --entrypoint cat "$1" "$2" | sha256sum | cut -c1-64; }
healthy(){ # image id
  for _ in $(seq 45); do
    c=$(sudo docker ps -qf name=bakata-commerce-proxy)
    if [ -n "$c" ] && [ "$(sudo docker inspect -f '{{.State.Health.Status}} {{.Image}}' "$c")" = "healthy $1" ]; then return 0; fi
    sleep 2
  done
  return 1
}
restore(){ # only the image line: other settings may have changed since apply
  prev=$(sudo sed -n 's/^COMMERCE_IMAGE=//p' "$backup") || die "no se pudo leer la copia anterior. Avisa ya."
  [[ "$prev" =~ ^sha256:[0-9a-f]{64}$ ]] || die "la copia anterior no tiene una imagen valida. Avisa ya."
  previous_id=$(sudo docker image inspect -f '{{.Id}}' "$prev" 2>/dev/null) || die "la imagen anterior no esta disponible. No se cambio nada."
  [ "$previous_id" = "$prev" ] || die "la imagen anterior no esta disponible. No se cambio nada."
  line=$(sudo sed -n '/^COMMERCE_IMAGE=/=' "$env_file") || die "no se pudo leer la configuracion actual. Avisa ya."
  if [ -n "$line" ]; then
    sudo sed -i "s|^COMMERCE_IMAGE=.*|COMMERCE_IMAGE=$prev|" "$env_file" || die "no se pudo restaurar la imagen anterior. Avisa ya."
  else
    sudo sed -i -e "\$a COMMERCE_IMAGE=$prev" "$env_file" || die "no se pudo restaurar la imagen anterior. Avisa ya."
    # sed cannot append after the last line of an empty file.
    if [ -z "$(image)" ]; then
      printf 'COMMERCE_IMAGE=%s\n' "$prev" | sudo tee -a "$env_file" >/dev/null || die "no se pudo restaurar la imagen anterior. Avisa ya."
    fi
  fi
  [ "$(image)" = "$prev" ] || die "no se pudo confirmar la imagen anterior. Avisa ya."
  sudo systemctl restart bakata-commerce-proxy.service || die "no se pudo reiniciar el proxy con la imagen anterior. Avisa ya."
  healthy "$prev" || die "se restauro la imagen anterior pero el proxy NO esta sano. Avisa ya."
}
exec 9>/tmp/mediaproxy.lock; flock -n 9 || die "ya hay otra ejecucion."
action=${1:-}
# Rollback never needs the image it replaces to be runnable.
if [ "$action" = rollback ]; then
  sudo test -f "$backup" || die "no hay copia anterior. No se cambio nada."
  restore; echo "ESTADO: imagen anterior restaurada y proxy sano."; exit 0
fi
current=$(image); [ -n "$current" ] || die "no encuentro la imagen configurada."
g=$(sum_in "$current" /opt/commerce/gateway.py); s=$(sum_in "$current" /etc/commerce/squid.conf)
case $action in
check)
  if [ "$g $s" = "$new_g $new_s" ]; then healthy "$current" || die "los archivos de Meta estan configurados pero el proxy no esta sano."; echo "ESTADO: los archivos de Meta YA estan permitidos."
  elif [ "$g $s" = "$old_g $old_s" ]; then healthy "$current" || die "el proxy no esta sano."; echo "ESTADO: listo para aplicar (archivos de Meta todavia no permitidos)."
  else die "los archivos del proxy no son los esperados. No se cambio nada."; fi ;;
apply)
  if [ "$g $s" = "$new_g $new_s" ]; then healthy "$current" || die "los archivos de Meta estan configurados pero el proxy no esta sano."; echo "ESTADO: los archivos de Meta ya estaban permitidos."; exit 0; fi
  [ "$g $s" = "$old_g $old_s" ] || die "archivos inesperados. No se cambio nada."
  healthy "$current" || die "el proxy no esta sano. No se cambio nada."
  work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
  sudo docker run --rm --network none --entrypoint cat "$current" /opt/commerce/gateway.py > "$work/gateway.py"
  sudo docker run --rm --network none --entrypoint cat "$current" /etc/commerce/squid.conf > "$work/squid.conf"
  sed -i 's/^    "graph.facebook.com.": "whatsapp",$/&\n    "lookaside.fbsbx.com.": "whatsapp_media",/' "$work/gateway.py"
  sed -i 's/^\(acl exact_providers dstdomain .*graph\.facebook\.com\)$/\1 lookaside.fbsbx.com/' "$work/squid.conf"
  [ "$(sha256sum < "$work/gateway.py" | cut -c1-64) $(sha256sum < "$work/squid.conf" | cut -c1-64)" = "$new_g $new_s" ] || die "el cambio no dio el resultado revisado. No se cambio nada."
  sudo docker tag "$current" bakata-commerce-proxy:pre-media || die "no se pudo fijar la imagen base. No se cambio nada."
  base_id=$(sudo docker image inspect -f '{{.Id}}' bakata-commerce-proxy:pre-media) || die "no se pudo verificar la imagen base. No se cambio nada."
  [ "$base_id" = "$current" ] || die "la imagen base no coincide con la imagen activa. No se cambio nada."
  printf 'FROM bakata-commerce-proxy:pre-media\nCOPY gateway.py /opt/commerce/gateway.py\nCOPY squid.conf /etc/commerce/squid.conf\n' > "$work/Dockerfile"
  sudo docker build -q --pull=false --network none -t bakata-commerce-proxy:media "$work" >/dev/null || die "no se pudo construir. No se cambio nada."
  new=$(sudo docker image inspect -f '{{.Id}}' bakata-commerce-proxy:media)
  [ "$(sum_in "$new" /opt/commerce/gateway.py) $(sum_in "$new" /etc/commerce/squid.conf)" = "$new_g $new_s" ] || die "imagen inesperada. No se cambio nada."
  sudo docker run --rm --network none --cap-add NET_ADMIN --entrypoint /usr/bin/python3 "$new" -c 'import sys,pwd; sys.path.insert(0,"/opt/commerce"); import gateway as g; g.nft(g.guard_script(pwd.getpwnam("proxy").pw_uid, pwd.getpwnam("unbound").pw_uid, pwd.getpwnam(g.MAIL_USER).pw_uid))' || die "las reglas de red no cargan. No se cambio nada."
  sudo cp -p "$env_file" "$backup" || die "no se pudo guardar la copia anterior. No se cambio nada."
  trap 'restore; rm -rf "$work"; echo "ALTO: interrumpido o fallo; volvi a la imagen anterior."' EXIT
  sudo sed -i "s|^COMMERCE_IMAGE=.*|COMMERCE_IMAGE=$new|" "$env_file"
  sudo systemctl restart bakata-commerce-proxy.service
  healthy "$new" || exit 1
  trap 'rm -rf "$work"' EXIT
  state=
  for _ in $(seq 15); do
    state=$(sudo docker exec "$(sudo docker ps -qf name=bakata-commerce-proxy)" cat /run/commerce-health.json) || state=
    case $state in *'"whatsapp_media": {"ok": true'*) break ;; esac
    sleep 2
  done
  echo "$state"
  case $state in
    *'"whatsapp_media": {"ok": true'*) echo "ESTADO: archivos de Meta permitidos y proxy sano. Para volver atras: mediaproxy rollback" ;;
    *) echo "ESTADO: aplicado y proxy sano, pero lookaside.fbsbx.com todavia no resuelve. Pega esta salida. Para volver atras: mediaproxy rollback" ;;
  esac ;;
*) die "usa: mediaproxy check, apply o rollback." ;;
esac
)
