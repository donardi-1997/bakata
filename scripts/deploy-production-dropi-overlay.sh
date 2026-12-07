#!/usr/bin/env bash
# Recreate only production WordPress with the persistent Dropi security overlay.
set -Eeuo pipefail
umask 077
[[ $EUID == 0 && $(hostname -s) == ip-172-26-1-7 ]] || exit 78
[[ $# == 1 && ( $1 == preflight || $1 == apply || $1 == rollback ) ]] || exit 64
mode=$1
repo=/home/ubuntu/bakata
wp=bakata-wordpress-1
db=bakata-db-1
state=/var/lib/bakata-production-release
backupbase=/var/backups/bakata
overlay=infra/research-worker/compose.credential-broker.yaml
ini=/etc/bakata/credential-broker/wordpress-credential-security.ini
runtime=/run/bakata-credential-broker
lock=/run/lock/bakata-deploy.lock
marker=$state/in-progress

g() { git -c safe.directory="$repo" -C "$repo" "$@"; }
dc() {
  docker compose -f "$repo/compose.yaml" -f "$repo/$overlay" \
    --project-name bakata "$@"
}
base_dc() {
  docker compose -f "$repo/compose.yaml" --project-name bakata "$@"
}
wordpress_health() {
  [[ $(docker inspect --format '{{.State.Status}}' "$wp") == running ]] \
    && [[ $(docker inspect --format '{{.State.Health.Status}}' "$wp") == healthy ]] \
    && [[ $(docker inspect --format '{{.Image}}' "$wp") == sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5 ]] \
    && [[ $(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/www/html"}}{{.Source}}{{end}}{{end}}' "$wp") == /var/lib/docker/volumes/bakata_wp_data/_data ]] \
    && [[ $(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/www/html/wp-content/plugins/bakata-core"}}{{.Source}}:{{.RW}}{{end}}{{end}}' "$wp") == "$repo/wp-content/plugins/bakata-core:false" ]] \
    && [[ $(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/www/html/wp-content/themes/bakata"}}{{.Source}}:{{.RW}}{{end}}{{end}}' "$wp") == "$repo/wp-content/themes/bakata:false" ]]
}
database_health() {
  [[ $(docker inspect --format '{{.State.Status}}' "$db") == running ]] \
    && [[ $(docker inspect --format '{{.State.Health.Status}}' "$db") == healthy ]] \
    && [[ $(docker inspect --format '{{.Image}}' "$db") == sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5 ]] \
    && [[ $(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/mysql"}}{{.Source}}{{end}}{{end}}' "$db") == /var/lib/docker/volumes/bakata_db_data/_data ]]
}
overlay_health() {
  wordpress_health \
    && [[ $(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/usr/local/etc/php/conf.d/zz-bakata-credential-security.ini"}}{{.Source}}:{{.RW}}{{end}}{{end}}' "$wp") == "$ini:false" ]] \
    && [[ $(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/run/bakata-credential-broker"}}{{.Source}}:{{.RW}}{{end}}{{end}}' "$wp") == "$runtime:false" ]] \
    && docker exec "$wp" php -r 'if (!in_array(strtolower((string)ini_get("zend.exception_ignore_args")),["1","on","true"],true) || !in_array(strtolower((string)ini_get("display_errors")),["","0","off","false"],true)) { exit(1); }'
}
http_code() {
  curl --silent --show-error --max-time 15 --output /dev/null \
    --write-out '%{http_code}' "$1"
}
preflight() {
  [[ -f "$repo/$overlay" && ! -L "$repo/$overlay" ]]
  [[ -f $ini && ! -L $ini && $(stat -c %u "$ini") == 0 ]]
  [[ -d $runtime && ! -L $runtime && $(stat -c %u "$runtime") == 0 ]]
  [[ -d $state && ! -L $state && $(stat -c %u "$state") == 0 ]]
  [[ -d $backupbase && ! -L $backupbase && $(df -Pk "$backupbase" | awk 'NR==2{print $4}') -ge 1048576 ]]
  [[ -f $lock && ! -L $lock && $(stat -c %u "$lock") == 0 ]]
  [[ ! -e $marker && ! -L $marker ]]
  [[ $(g branch --show-current) == main ]]
  [[ -z $(g status --porcelain -- compose.yaml "$overlay") ]]
  g merge-base --is-ancestor HEAD origin/main
  [[ $(docker inspect --format '{{.State.Status}}' "$wp") == running ]]
  database_health
  wordpress_health
  systemctl is-enabled --quiet bakata-credential-broker.socket
  systemctl is-active --quiet bakata-credential-broker.socket
  systemctl is-enabled --quiet bakata-credential-pki-renew.timer
  systemctl is-active --quiet bakata-credential-pki-renew.timer
  dc config --quiet
}
check_after_apply() {
  local original_db_id=$1
  overlay_health || return 1
  database_health || return 1
  [[ $(docker inspect --format '{{.Id}}' "$db") == "$original_db_id" ]] || return 1
  [[ $(http_code https://bakata.store/) == 200 ]] || return 1
  [[ $(http_code 'https://bakata.store/wp-admin/admin.php?page=bakata-dropi-connection') == 302 ]] || return 1
}
rollback_base() {
  local original_db_id=$1
  base_dc up -d --no-deps --force-recreate --pull never \
    --wait --wait-timeout 120 wordpress >/dev/null 2>&1 || return 1
  wordpress_health || return 1
  database_health || return 1
  [[ $(docker inspect --format '{{.Id}}' "$db") == "$original_db_id" ]] || return 1
  [[ $(http_code https://bakata.store/) == 200 ]] || return 1
}

cd "$repo"
[[ -f $lock && ! -L $lock && $(stat -c %u "$lock") == 0 ]]
exec 9<> "$lock"
flock -n 9 || exit 75
new_rollback_record() {
  local snapshot=$1 new_marker=$2 original_wp_id=$3 original_db_id=$4 stamp=$5
  [[ ! -e $snapshot && ! -L $snapshot ]]
  {
    printf 'created_utc=%s\n' "$stamp"
    printf 'wordpress_container_id=%s\n' "$original_wp_id"
    printf 'wordpress_image_id=%s\n' "$(docker inspect --format '{{.Image}}' "$wp")"
    printf 'wordpress_volume=/var/lib/docker/volumes/bakata_wp_data/_data\n'
    printf 'mariadb_container_id=%s\n' "$original_db_id"
    printf 'mariadb_image_id=%s\n' "$(docker inspect --format '{{.Image}}' "$db")"
    printf 'mariadb_volume=/var/lib/docker/volumes/bakata_db_data/_data\n'
    for path in "$repo/compose.yaml" "$repo/$overlay" "$ini"; do
      if [[ -f $path && ! -L $path ]]; then
        sha256sum "$path"
      else
        printf 'missing_or_symlink=%s\n' "$path"
      fi
    done
  } > "$snapshot"
  chown root:root "$snapshot"
  chmod 0600 "$snapshot"
  python3 - "$snapshot" "$new_marker" "$state" <<'PY'
import os
import stat
import sys

snapshot, marker, state = sys.argv[1:]
flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
snapshot_fd = os.open(snapshot, flags)
try:
    info = os.fstat(snapshot_fd)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != 0
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o600
    ):
        raise SystemExit("rollback snapshot permissions invalid")
    os.fsync(snapshot_fd)
finally:
    os.close(snapshot_fd)
snapshot_dir = os.open(os.path.dirname(snapshot), os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(snapshot_dir)
finally:
    os.close(snapshot_dir)
with open(marker, "x", encoding="ascii") as stream:
    stream.write(snapshot + "\n")
    stream.flush()
    os.fsync(stream.fileno())
fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(fd)
finally:
    os.close(fd)
PY
}
finish_marker() {
  local destination=$1
  mv -- "$marker" "$destination"
  python3 - "$state" <<'PY'
import os
import sys

fd = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(fd)
finally:
    os.close(fd)
PY
}
if [[ $mode == rollback ]]; then
  [[ -d $state && ! -L $state && $(stat -c %u "$state") == 0 ]]
  [[ ! -L $marker ]] || exit 78
  database_health
  db_id=$(docker inspect --format '{{.Id}}' "$db")
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  if [[ -e $marker ]]; then
    mapfile -t marker_lines < "$marker"
    [[ ${#marker_lines[@]} == 1 ]]
    snapshot=${marker_lines[0]}
    [[ $snapshot == "$backupbase"/credential-overlay-before-*.txt ]]
    [[ -f $snapshot && ! -L $snapshot && $(stat -c %u "$snapshot") == 0 ]]
    original_db_id=$(awk -F= '$1=="mariadb_container_id"{print $2}' "$snapshot")
    [[ -n $original_db_id && $db_id == "$original_db_id" ]]
  else
    wp_id=$(docker inspect --format '{{.Id}}' "$wp")
    snapshot="$state/credential-overlay-rollback-$stamp.txt"
    new_rollback_record "$snapshot" "$marker" "$wp_id" "$db_id" "$stamp"
  fi
  if rollback_base "$db_id"; then
    finish_marker "$state/rolled-back-$stamp"
    printf 'PRODUCTION_DROPI_OVERLAY_ROLLBACK_PASS db=%s\n' "$db_id"
    exit 0
  fi
  printf 'PRODUCTION_DROPI_OVERLAY_ROLLBACK_UNCERTAIN\n' >&2
  exit 2
fi

preflight
if [[ $mode == preflight ]]; then
  printf 'PRODUCTION_DROPI_OVERLAY_PREFLIGHT_PASS wp=%s db=%s\n' \
    "$(docker inspect --format '{{.Id}}' "$wp")" \
    "$(docker inspect --format '{{.Id}}' "$db")"
  exit 0
fi

db_id=$(docker inspect --format '{{.Id}}' "$db")
wp_id=$(docker inspect --format '{{.Id}}' "$wp")
stamp=$(date -u +%Y%m%dT%H%M%SZ)
snapshot="$backupbase/credential-overlay-before-$stamp.txt"
new_rollback_record "$snapshot" "$marker" "$wp_id" "$db_id" "$stamp"
if dc up -d --no-deps --force-recreate --pull never \
    --wait --wait-timeout 120 wordpress >/dev/null 2>&1 \
    && check_after_apply "$db_id"; then
  finish_marker "$state/succeeded-$stamp"
  printf 'PRODUCTION_DROPI_OVERLAY_APPLY_PASS wp=%s db=%s\n' \
    "$(docker inspect --format '{{.Id}}' "$wp")" "$db_id"
  exit 0
fi

printf 'PRODUCTION_DROPI_OVERLAY_APPLY_FAILED\n' >&2
if rollback_base "$db_id"; then
  finish_marker "$state/rolled-back-$stamp"
  printf 'PRODUCTION_DROPI_OVERLAY_ROLLBACK_PASS db=%s\n' "$db_id" >&2
  exit 1
fi
printf 'PRODUCTION_DROPI_OVERLAY_ROLLBACK_UNCERTAIN\n' >&2
exit 2
