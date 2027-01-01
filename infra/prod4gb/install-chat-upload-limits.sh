#!/bin/bash
# Let the WordPress admin accept the videos of Chats (16 MB): PHP upload_max_filesize 17M and post_max_size 20M,
# only under wp-admin/. PROD host only. Idempotent, and undoes what it did if a check fails.
# Usage: install-chat-upload-limits.sh [--check|--apply|--rollback]
#
# The limits are one wp-admin/.htaccess in the WordPress data volume (the image runs PHP inside Apache, without a
# php.ini: 2M and 8M). The volume survives releases, which re-create the container and would lose a PHP ini written
# into it. Nothing is restarted or reloaded: Apache reads the file on each request. The public side keeps 2M and 8M.
#   --check     changes no setting: whether the file is there and whether nginx accepts a body of 18 MiB. With the
#               file in place it also asks PHP for the limits (a probe file that is removed at once), and it exits
#               with an error if they do not hold: the file being there does not prove the limits.
#   --apply     writes the file, then proves three things: nginx accepts 18 MiB, PHP answers 17M/20M in wp-admin
#               (a probe file that is removed at once) and login still answers. Any failure after the file is
#               installed removes what this run wrote.
#   --rollback  removes the file, only if it is exactly the one this script writes
# A wp-admin/.htaccess with any other content, or a link, is never touched.
set -euo pipefail
set +x

if [ "${BCC_REHEARSAL:-}" = 1 ]; then
  : "${HOST:?}" "${WP:?}" "${VOL:?}" "${LOCK:?}"
else
  HOST=ip-172-26-7-217
  WP=bakata-cutover-wp
  VOL=/var/lib/docker/volumes/bakata-cutover-wp-data-v1/_data
  LOCK=/run/lock/bakata-candidate-ops.lock
fi
ADMIN=$VOL/wp-admin
DEST=$ADMIN/.htaccess
MODE=${1:---check}
case "$MODE" in --check|--apply|--rollback) ;; *) echo "usage: $0 [--check|--apply|--rollback]" >&2; exit 2 ;; esac
[ $# -le 1 ] || { echo "usage: $0 [--check|--apply|--rollback]" >&2; exit 2; }

[ "$(hostname -s)" = "$HOST" ] || { echo "wrong host" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "root required" >&2; exit 2; }
[ -f "$ADMIN/admin-post.php" ] || { echo "WordPress is not where expected; nothing changed" >&2; exit 2; }

content() {
  cat <<'HTACCESS'
# Bakata: photos and videos sent from Chats (up to 16 MB). Managed by install-chat-upload-limits.sh.
<IfModule mod_php.c>
php_value upload_max_filesize 17M
php_value post_max_size 20M
</IfModule>
HTACCESS
}
# missing | applied | different
state() {
  if [ -L "$DEST" ]; then echo different
  elif [ ! -e "$DEST" ]; then echo missing
  elif [ -f "$DEST" ] && content | cmp -s - "$DEST"; then echo applied
  else echo different; fi
}
get() { curl -sS --max-time 30 -o /dev/null -w '%{http_code}' --resolve bakata.store:443:127.0.0.1 "https://bakata.store$1" 2>/dev/null || printf 000; }
# 18 MiB of zeros with no session: only what nginx does with the size matters. WordPress ignores the request.
nginx_accepts() {
  local code
  code=$(head -c 18874368 /dev/zero | curl -sS --max-time 90 -o /dev/null -w '%{http_code}' --resolve bakata.store:443:127.0.0.1 \
    -H 'Content-Type: application/octet-stream' --data-binary @- https://bakata.store/wp-admin/admin-post.php 2>/dev/null) || true
  case "$code" in
    200|302|400|403) return 0 ;;
    413) echo "nginx rejects a body of 18 MiB (HTTP 413): client_max_body_size is smaller than expected" >&2 ;;
    *) echo "nginx did not answer the 18 MiB test as expected (HTTP ${code:-000})" >&2 ;;
  esac
  return 1
}

PROBE=; TMP=; CREATED=0
# On every exit: temporary files go, and a run that did not finish takes back what it installed, whatever stopped it.
cleanup() {
  [ -z "$PROBE" ] || rm -f -- "$PROBE" || echo "ALTO: no se pudo quitar $PROBE. Avisa ya." >&2
  [ -z "$TMP" ] || rm -f -- "$TMP" || echo "could not remove $TMP" >&2
  [ "$CREATED" != 1 ] || take_back
}
undo() {
  # Only the file this run wrote, and only while it is still that file.
  if [ "$CREATED" = 1 ] && [ "$(state)" = applied ]; then
    rm -f -- "$DEST" || { echo "ALTO: no se pudo quitar $DEST. Avisa ya." >&2; return 1; }
    echo "removed what this run had written" >&2
  fi
  CREATED=0
}
# Undo and say only what is true: "as before" needs the removal to have worked.
take_back() {
  if undo; then echo "ALTO: no se aplico; los limites siguen como antes." >&2
  else echo "ALTO: no se aplico, pero el cambio puede seguir puesto en $DEST. Avisa ya." >&2; fi
  CREATED=0
}
fail() { echo "$1" >&2; take_back; exit 1; }
on_signal() { undo || true; exit 130; }
# Sets NOW to what PHP really uses for a request under wp-admin, asked from inside the container. Not called in a
# subshell, so an interrupted run still removes the probe.
effective() {
  NOW=
  PROBE=$(mktemp "$ADMIN/bakata-limits-XXXXXXXXXXXX.php") || return 0
  { printf '%s\n' '<?php echo ini_get("upload_max_filesize"), " ", ini_get("post_max_size");' > "$PROBE" && chmod 644 "$PROBE"; } || return 0
  NOW=$(docker exec "$WP" curl -sS --max-time 20 "http://127.0.0.1/wp-admin/${PROBE##*/}" 2>/dev/null) || NOW=
  if rm -f -- "$PROBE"; then PROBE=; else NOW=; fi
}

if [ "$MODE" = --check ]; then
  case "$(state)" in
    applied)
      trap cleanup EXIT; trap on_signal INT TERM HUP
      why=
      nginx_accepts || why="nginx no acepta el tamano"
      if [ -z "$why" ]; then
        effective
        [ "$NOW" = "17M 20M" ] || why="PHP no aplica 17M y 20M en wp-admin (respondio: ${NOW:-nada})"
      fi
      [ -z "$why" ] || { echo "ESTADO: el archivo del limite esta presente, pero los limites quedan NO verificados: $why."; exit 1; }
      echo "ESTADO: limite aplicado y verificado: nginx acepta 18 MiB y PHP usa 17M y 20M en wp-admin." ;;
    different) echo "ESTADO: hay un wp-admin/.htaccess DISTINTO del esperado; --apply no lo tocaria." ;;
    missing)
      nginx_accepts || { echo "ESTADO: NO listo, nginx no acepta el tamano. No se cambio nada."; exit 1; }
      echo "ESTADO: listo para aplicar (hoy PHP usa sus limites de fabrica, 2M y 8M)." ;;
  esac
  exit 0
fi

exec 9>>"$LOCK" || { echo "cannot open lock" >&2; exit 6; }
flock -n -x 9 || { echo "another operation holds the lock; aborting" >&2; exit 6; }
trap cleanup EXIT; trap on_signal INT TERM HUP
HAVE=$(state)
[ "$HAVE" != different ] || { echo "wp-admin/.htaccess is not the file this script writes; nothing changed" >&2; exit 2; }
[ "$(docker inspect -f '{{.State.Running}}' "$WP" 2>/dev/null || true)" = true ] || { echo "the WordPress container is not running; nothing changed" >&2; exit 2; }

if [ "$MODE" = --rollback ]; then
  [ "$HAVE" = applied ] || { echo "ESTADO: el limite no estaba aplicado. No se cambio nada."; exit 0; }
  rm -f -- "$DEST"
  effective; code=$(get /wp-login.php)
  [ "$code" = 200 ] || { echo "the file was removed, but login answered $code. Report it now." >&2; exit 1; }
  echo "ESTADO: limite quitado; wp-admin usa ahora: ${NOW:-sin respuesta}."
  exit 0
fi

nginx_accepts || fail "nothing was written"
if [ "$HAVE" = missing ]; then
  TMP=$(mktemp "$ADMIN/.bakata-limits.XXXXXX")
  content > "$TMP"
  chown "$(stat -c %u "$ADMIN/admin-post.php"):$(stat -c %g "$ADMIN/admin-post.php")" "$TMP"
  chmod 644 "$TMP"
  CREATED=1
  # -n: a file that appeared meanwhile is never replaced.
  mv -n -- "$TMP" "$DEST"
  [ "$(state)" = applied ] || fail "the file could not be written"
fi
effective
[ "$NOW" = "17M 20M" ] || fail "PHP does not apply the limits in wp-admin (it answered: ${NOW:-nothing})"
code=$(get /wp-login.php)
[ "$code" = 200 ] || fail "login answered $code"
CREATED=0
if [ "$HAVE" = applied ]; then echo "ESTADO: el limite ya estaba aplicado; las comprobaciones pasaron de nuevo."
else echo "ESTADO: el admin acepta ahora archivos de 17M (20M por envio); la parte publica sigue igual. Para volver atras: --rollback"; fi
