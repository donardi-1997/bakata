#!/usr/bin/env bash
# Owner-authorized, one-time RC3 production adapter. No GitHub OIDC or Dev CD.
set -Eeuo pipefail
umask 077
[[ $EUID == 0 && $(hostname -s) == ip-172-26-1-7 ]] || exit 78
[[ $# == 1 && ( $1 == --preflight || $1 == --execute ) ]] || exit 64
mode=$1
repo=/home/ubuntu/bakata
previous=55c594b04dd49c9a6f3fbc82726e89760517bc65
target=9772c8d1ef4d5be313ac887be57f7709c32dae4f
wp=bakata-wordpress-1
db=bakata-db-1
state=/var/lib/bakata-production-release
backupbase=/var/backups/bakata
# Private backup umask must never leak into web-readable Git checkout files.
g() { (umask 022; runuser -u ubuntu -- git -C "$repo" "$@"); }
durable_sync() {
  python3 - "$@" <<'PY'
import os
import sys

for item in sys.argv[1:]:
    kind, separator, path = item.partition(":")
    if not separator or not path or kind not in {"d", "f"}:
        raise SystemExit("invalid durable-sync path")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    if kind == "d":
        flags |= os.O_DIRECTORY
    descriptor = os.open(path, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
PY
}
cd "$repo"
[[ -f /run/lock/bakata-deploy.lock && ! -L /run/lock/bakata-deploy.lock ]]
[[ $(stat -c %u /run/lock/bakata-deploy.lock) == 0 ]]
exec 9<>/run/lock/bakata-deploy.lock
flock -w 60 9
[[ ! -e "$state/in-progress" && ! -L "$state/in-progress" ]]
[[ $(g branch --show-current) == main && $(g rev-parse HEAD) == "$previous" ]]
g diff --quiet
g diff --cached --quiet
g merge-base --is-ancestor "$target" origin/main
g merge-base --is-ancestor "$previous" "$target"
[[ $(docker inspect --format '{{.State.Status}}' "$wp") == running ]]
[[ $(docker inspect --format '{{.State.Health.Status}}' "$db") == healthy ]]
[[ $(docker inspect --format '{{.Image}}' "$wp") == sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5 ]]
[[ $(docker inspect --format '{{.Image}}' "$db") == sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5 ]]
[[ $(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/www/html"}}{{.Source}}{{end}}{{end}}' "$wp") == /var/lib/docker/volumes/bakata_wp_data/_data ]]
[[ $(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/www/html/wp-content/plugins/bakata-core"}}{{.Source}}:{{.RW}}{{end}}{{end}}' "$wp") == "$repo/wp-content/plugins/bakata-core:false" ]]
[[ $(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/www/html/wp-content/themes/bakata"}}{{.Source}}:{{.RW}}{{end}}{{end}}' "$wp") == "$repo/wp-content/themes/bakata:false" ]]
[[ $(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/mysql"}}{{.Source}}{{end}}{{end}}' "$db") == /var/lib/docker/volumes/bakata_db_data/_data ]]
[[ ! -e /var/lib/docker/volumes/bakata_wp_data/_data/.maintenance ]]
[[ $(df -Pk "$backupbase" | awk 'NR==2{print $4}') -ge 2097152 ]]
# Preserve the three existing ignored local font assets; reject other overlays.
fonts=(wp-content/themes/bakata/assets/fonts/inter-italic.woff2 wp-content/themes/bakata/assets/fonts/inter.woff2 wp-content/themes/bakata/assets/fonts/plus-jakarta-sans.woff2)
[[ -z $(g ls-files --others --exclude-standard -- wp-content/plugins/bakata-core wp-content/themes/bakata) ]]
[[ $(g ls-files --others --ignored --exclude-standard -- wp-content/plugins/bakata-core wp-content/themes/bakata) == "$(printf '%s\n' "${fonts[@]}")" ]]
for p in "${fonts[@]}"; do
  [[ -f $p && ! -L $p ]]
  if g cat-file -e "$target:$p" 2>/dev/null; then exit 1; fi
done
docker compose config --quiet
http() { curl --silent --show-error --max-time 15 --output /dev/null --write-out '%{http_code}' https://bakata.store/; }
[[ $(http) == 200 ]]
# Check exact Git payload in an offline PHP process, not a second WordPress.
stage=$(mktemp -d /tmp/bakata-prod-rc3.XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT
chmod 755 "$stage"
sha256sum "${fonts[@]}" > "$stage/font-checksums"
g archive "$target" wp-content/plugins/bakata-core wp-content/themes/bakata | tar -x -C "$stage"
docker run --rm --pull=never --network none --read-only --memory=256m --cpus=0.5 --pids-limit=64 --cap-drop ALL --security-opt no-new-privileges --user 33:33 --mount "type=bind,src=$stage,dst=/src,readonly" --entrypoint sh 5514072bf6fa -ec 'find /src -name "*.php" -exec php -l {} + >/dev/null'
# Verify readability through the same numeric UID and mount mechanism as WordPress.
app_readable() {
  docker run --rm --pull=never --network none --read-only --memory=128m --cpus=0.5 --pids-limit=32 --cap-drop ALL --security-opt no-new-privileges --user 33:33 --mount "type=bind,src=$repo/wp-content/plugins/bakata-core,dst=/core,readonly" --mount "type=bind,src=$repo/wp-content/themes/bakata,dst=/theme,readonly" --entrypoint sh 5514072bf6fa -ec 'test -r /core/bakata-core.php; test -r /theme/functions.php; test -z "$(find /core /theme -type f ! -readable -print -quit)"; test -z "$(find /core /theme -type d ! -executable -print -quit)"'
}
app_readable
echo PREFLIGHT_PASS
[[ $mode == --execute ]] || exit 0
# Explicit one-shot execution with a durable marker. No automatic retry.
install -d -m 700 -o root -g root "$state"
durable_sync "d:$state" d:/var/lib
[[ ! -e "$state/in-progress" && ! -L "$state/in-progress" ]]
stamp=$(date -u +%Y%m%dT%H%M%SZ)
backup=$(mktemp -d "$backupbase/release-rc3-$stamp.XXXXXXXX")
printf '%s\n' "$previous" "$target" "$backup" > "$state/in-progress"
durable_sync "f:$state/in-progress" "d:$state"
# Any incomplete rollback retains the marker and backup for reconciliation.
smoke() {
  local expected=$1
  [[ $(g rev-parse HEAD) == "$expected" ]] || return 1
  g diff --quiet && g diff --cached --quiet || return 1
  sha256sum -c "$stage/font-checksums" >/dev/null || return 1
  [[ $(docker inspect --format '{{.State.Health.Status}}' "$db") == healthy ]] || return 1
  app_readable || { echo SMOKE_READABILITY_FAILED; return 1; }
  local check
  for check in 'core is-installed' 'plugin is-active woocommerce' 'plugin is-active bakata-core' 'theme is-active bakata'; do
    docker compose run --rm --no-deps -T --pull never cli wp $check >"$backup/smoke-private.log" 2>&1 || { echo "SMOKE_FAILED $check"; return 1; }
    echo "PASS $check"
  done
  docker compose run --rm --no-deps -T --pull never cli wp eval 'if (wp_parse_url(home_url(),PHP_URL_HOST)!=="bakata.store" || !class_exists("WooCommerce") || !class_exists("Bakata\\Core\\Intelligence\\AdminPanel")) { exit(1); } if (class_exists("Bakata\\Core\\Payments\\MercadoPagoWebhookRuntime") && \Bakata\Core\Payments\MercadoPagoWebhookRuntime::enabled()) { exit(1); }' >"$backup/smoke-private.log" 2>&1 || { echo SMOKE_SITE_IDENTITY_FAILED; return 1; }
  local i
  for i in 1 2 3 4 5; do
    if [[ $(http) == 200 ]]; then echo HTTP_SMOKE_PASS; return 0; fi
    sleep 2
  done
  echo HTTP_SMOKE_FAILED
  return 1
}
rollback() {
  local rc=$?
  trap - EXIT
  set +e
  echo "RELEASE_FAILED rc=$rc"
  docker compose stop --timeout 30 wordpress >/dev/null 2>&1
  local stopped=$?
  local head
  head=$(g rev-parse HEAD)
  if [[ $stopped == 0 && ( $head == "$target" || $head == "$previous" ) ]]; then
    if [[ $head == "$target" ]]; then
      g reset --keep "$previous" >/dev/null 2>&1 || { echo ROLLBACK_UNCERTAIN; rm -rf -- "$stage"; exit 2; }
    fi
    if g diff --quiet && g diff --cached --quiet && docker compose up -d --no-deps --pull never --wait --wait-timeout 90 wordpress >/dev/null 2>&1 && smoke "$previous"; then
      echo ROLLBACK_PASS
      mv -- "$state/in-progress" "$state/rolled-back-$stamp"
      rm -rf -- "$stage"
      exit 1
    fi
  fi
  echo ROLLBACK_UNCERTAIN
  rm -rf -- "$stage"
  exit 2
}
trap rollback EXIT
# Stop the application writer once, back up DB and WP volume, then switch code.
docker compose stop --timeout 30 wordpress >/dev/null 2>&1
[[ $(docker inspect --format '{{.State.Running}}' "$wp") == false ]]
docker exec "$db" sh -ec 'export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec mariadb-dump --user=root --single-transaction --quick --routines --events --triggers --databases "$MARIADB_DATABASE"' 2>"$backup/dump.stderr" | gzip -c > "$backup/database.sql.gz"
tar -C /var/lib/docker/volumes/bakata_wp_data/_data -czf "$backup/wordpress.tar.gz" .
g archive "$previous" | gzip -c > "$backup/application.tar.gz"
tar -czf "$backup/local-fonts.tar.gz" -- "${fonts[@]}"
cp "$stage/font-checksums" "$backup/font-checksums"
printf '%s\n' "$previous" > "$backup/git-commit"
docker inspect --format '{{.Name}} {{.Image}}' "$wp" "$db" > "$backup/image-ids"
gzip -t "$backup/database.sql.gz"
tar -tzf "$backup/wordpress.tar.gz" >/dev/null
tar -tzf "$backup/application.tar.gz" >/dev/null
tar -tzf "$backup/local-fonts.tar.gz" >/dev/null
(cd "$backup"; sha256sum database.sql.gz wordpress.tar.gz application.tar.gz local-fonts.tar.gz font-checksums git-commit image-ids > SHA256SUMS; sha256sum -c SHA256SUMS)
echo BACKUP_VERIFIED
g merge --ff-only --no-overwrite-ignore "$target" >/dev/null
[[ $(g rev-parse HEAD) == "$target" ]]
app_readable || { echo CHECKOUT_READABILITY_FAILED; exit 1; }
echo CHECKOUT_READABILITY_PASS
docker compose config --quiet
docker compose up -d --no-deps --pull never --wait --wait-timeout 90 wordpress >"$backup/compose-private.log" 2>&1 || { echo COMPOSE_UP_FAILED; exit 1; }
echo COMPOSE_UP_PASS
smoke "$target"
echo "PRODUCTION_RC3_PASS $target"
printf '%s\n' "$target" > "$state/last-success"
mv -- "$state/in-progress" "$state/succeeded-$stamp"
trap 'rm -rf -- "$stage"' EXIT
echo "BACKUP_REF $(basename "$backup")"
