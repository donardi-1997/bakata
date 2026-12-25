#!/bin/bash
# Template of a host step. Replace every @NAME@. Spanish output: the owner runs it and pastes it back.
#
# Line for the owner (PowerShell); $k is the path of her SSH key, @SHA@ the sha256 of the package:
# scp -i $k "$HOME\Documents\bakata-deploy\@STEP@.tgz" ubuntu@@IP@:/tmp/; if ($?) { ssh -t -i $k ubuntu@@IP@ 'sudo install -d -m 700 /root/@STEP@ && sudo install -m 600 /tmp/@STEP@.tgz /root/@STEP@/@STEP@.tgz && sudo sha256sum /root/@STEP@/@STEP@.tgz | grep -q ^@SHA@ && sudo tar -xzf /root/@STEP@/@STEP@.tgz -C /root/@STEP@ && sudo bash /root/@STEP@/step.sh || echo NO-COMPLETADO' }
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
TARGET=@REAL_PATH_READ_FROM_THE_SERVER@
NEW=$HERE/@NEW_FILE@
KNOWN=$HERE/@COPY_OF_THE_INSTALLED_FILE@
CLOSES=@YES_IF_THE_STEP_CLOSES_ACCESS_ELSE_NO@
stop() { echo "DETENIDO: $1. No cambie nada."; exit 2; }
works() { @COMMAND_THAT_PROVES_THE_SERVICE_ANSWERS@; }
valid() { @VALIDATE_THE_CONFIGURATION@; }
reload() { @RELOAD_THE_SERVICE@; }

case "$CLOSES" in yes|no) ;; *) stop "falta decir si este paso cierra algo" ;; esac
[ "$(id -u)" = 0 ] || stop "hace falta root"
exec 9>/run/@STEP@.lock; flock -n 9 || stop "ya hay otra ejecucion en curso"
if cmp -s "$TARGET" "$NEW"; then  # Nothing to do, so nothing to undo: a failed check must not reopen a closure.
  works && { echo "Ya estaba puesto y responde. LISTO"; exit 0; }
  echo "Ya estaba puesto, pero no responde. No cambie nada; avisar."; exit 1
fi
if ! cmp -s "$TARGET" "$KNOWN"; then diff "$KNOWN" "$TARGET" | head -60; stop "el archivo instalado no es el esperado"; fi

failed() {
  trap '' HUP INT TERM
  if [ "$CLOSES" = yes ]; then  # A closure stays closed, whatever fails afterwards.
    valid && reload
    echo "ATENCION: $1. No vuelvo atras porque este paso cierra. Responde: $(works && echo si || echo no). Avisar ya."; exit 1
  fi
  install -m 644 -o root -g root "$KNOWN" "$TARGET"; reload
  echo "NO ALCANZO: $1. Archivo anterior: $(cmp -s "$KNOWN" "$TARGET" && echo restaurado || echo "NO RESTAURADO, AVISAR YA"). Responde: $(works && echo si || echo "NO, AVISAR YA")"; exit 1
}
# Nothing is live until reload: put the file back and say that nothing changed.
unused() {
  trap '' HUP INT TERM
  install -m 644 -o root -g root "$KNOWN" "$TARGET"
  echo "NO ALCANZO: $1. El servicio sigue como estaba$([ "$CLOSES" = yes ] && echo ", ABIERTO"). Archivo anterior: $(cmp -s "$KNOWN" "$TARGET" && echo restaurado || echo "NO RESTAURADO, AVISAR YA")"; exit 1
}
trap 'failed "se corto la ejecucion"' HUP INT TERM
install -m 644 -o root -g root "$NEW" "$TARGET" && cmp -s "$NEW" "$TARGET" || unused "no se pudo escribir"
valid || unused "configuracion invalida"
reload || failed "no recargo"
works || failed "el servicio no responde"
echo "LISTO"
