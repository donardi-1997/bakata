# Owner step: the installed daily backup stops copying the private WhatsApp media
# (wp-content/bakata-private-media). Source it in the server shell, then:
# backupexclude check | apply | rollback
# The daily timer and service are not touched and no backup is started.
backupexclude()(
set -euo pipefail
target=${BAKATA_BACKUP_SCRIPT:-/usr/local/sbin/bakata-prod-backup}
previous=$target.pre-media
old=24282f97fe93f360e3a321cb2f5f76f91928a178cd681f1bb66bd6a94817ca23
new=604f0d08edd452658d372f8c195b490307915b63cb72794ed5184c2928ce914e
exclude=--exclude=./wp-content/bakata-private-media
die(){ echo "ALTO: $*"; exit 1; }
sum_of(){ sudo cat "$1" | sha256sum | cut -c1-64; }
restore(){
  sudo cp -p "$previous" "$target.tmp" && sudo mv -f "$target.tmp" "$target" || die "no se pudo restaurar el script anterior. Avisa ya."
  [ "$(sum_of "$target")" = "$old" ] || die "no se pudo confirmar el script anterior. Avisa ya."
}
drained(){
  local status
  local not_ready='NO LISTO: respaldo diario en curso o estado no confirmado. No despliegues archivos privados; repite backupexclude check.'
  status=$(sudo systemctl show --property=LoadState,ActiveState bakata-prod-backup.service 2>/dev/null) || die "$not_ready"
  status=$'\n'$status$'\n'
  [[ $status == *$'\nLoadState=loaded\n'* && $status == *$'\nActiveState=inactive\n'* ]] || die "$not_ready"
}
lock=/run/bakata-backupexclude.lock
if [ "$target" != /usr/local/sbin/bakata-prod-backup ]; then lock=$target.lock; fi
sudo touch "$lock" && sudo chmod 644 "$lock" || die "no se pudo preparar el bloqueo. No se cambio nada."
exec 9<"$lock"; flock -n 9 || die "ya hay otra ejecucion."
action=${1:-}
case $action in check|apply|rollback) ;; *) die "usa: backupexclude check, apply o rollback." ;; esac
sudo test -f "$target" || die "no encuentro el script de respaldo instalado. No se cambio nada."
current=$(sum_of "$target")
case $action in
check)
  if [ "$current" = "$new" ]; then drained; echo "ESTADO: el respaldo diario YA excluye los archivos privados."
  elif [ "$current" = "$old" ]; then echo "ESTADO: listo para aplicar (el respaldo diario todavia los copia)."
  else die "el script de respaldo instalado no es el esperado. No se cambio nada."; fi ;;
apply)
  if [ "$current" = "$new" ]; then drained; echo "ESTADO: el respaldo diario ya excluia los archivos privados."; exit 0; fi
  [ "$current" = "$old" ] || die "el script de respaldo instalado no es el esperado. No se cambio nada."
  # The tar inside the WordPress container must accept the options before anything changes.
  sudo docker exec bakata-cutover-wp tar czf - --anchored "$exclude" -C /var/www/html ./wp-includes/version.php >/dev/null || die "el tar de WordPress no acepto la exclusion. No se cambio nada."
  work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
  sudo cat "$target" | sed "s|tar czf - -C /var/www/html \. >|tar czf - --anchored $exclude -C /var/www/html . >|" > "$work/new"
  [ "$(sha256sum < "$work/new" | cut -c1-64)" = "$new" ] || die "el cambio no dio el resultado revisado. No se cambio nada."
  bash -n "$work/new" || die "el script nuevo no es valido. No se cambio nada."
  sudo cp -p "$target" "$previous" || die "no se pudo guardar la copia anterior. No se cambio nada."
  [ "$(sum_of "$previous")" = "$old" ] || die "la copia anterior no quedo bien. No se cambio nada."
  # cp -p keeps owner and mode; the rename replaces the script in one step.
  sudo cp -p "$target" "$target.tmp" || die "no se pudo preparar el script nuevo. No se cambio nada."
  sudo tee "$target.tmp" < "$work/new" >/dev/null || die "no se pudo preparar el script nuevo. No se cambio nada."
  [ "$(sum_of "$target.tmp")" = "$new" ] || die "el script preparado no coincide. No se cambio nada."
  trap 'restore; rm -rf "$work"; echo "ALTO: interrumpido o fallo; quedo el script anterior."' EXIT
  sudo mv -f "$target.tmp" "$target"
  [ "$(sum_of "$target")" = "$new" ] || exit 1
  trap 'rm -rf "$work"' EXIT
  # After replacement, future starts open the new script. Do not certify an old run.
  drained
  echo "ESTADO: el respaldo diario ya no copia los archivos privados. Para volver atras: backupexclude rollback" ;;
rollback)
  if [ "$current" = "$old" ]; then echo "ESTADO: el script anterior ya esta instalado. No se cambio nada."; exit 0; fi
  [ "$current" = "$new" ] || die "el script de respaldo instalado no es el de este paso. No se cambio nada."
  sudo test -f "$previous" || die "no hay copia anterior. No se cambio nada."
  [ "$(sum_of "$previous")" = "$old" ] || die "la copia anterior no es la esperada. No se cambio nada."
  restore; echo "ESTADO: script anterior restaurado. El respaldo diario VUELVE a copiar los archivos privados." ;;
esac
)
