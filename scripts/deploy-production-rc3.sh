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
g() { runuser -u ubuntu -- git -C "$repo" "$@"; }
cd "$repo"
[[ -f /run/lock/bakata-deploy.lock && ! -L /run/lock/bakata-deploy.lock ]]
[[ $(stat -c %u /run/lock/bakata-deploy.lock) == 0 ]]
exec 9<>/run/lock/bakata-deploy.lock
flock -w 60 9
[[ ! -e "$state/in-progress" ]]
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
echo PREFLIGHT_PASS
[[ $mode == --execute ]] || exit 0
# Explicit one-shot execution with a durable marker. No automatic retry.
install -d -m 700 -o root -g root "$state"
[[ ! -e "$state/in-progress" ]]
stamp=$(date -u +%Y%m%dT%H%M%SZ)
backup=$(mktemp -d "$backupbase/release-rc3-$stamp.XXXXXXXX")
printf '%s\n' "$previous" "$target" "$backup" > "$state/in-progress"
# Any incomplete rollback retains the marker and backup for reconciliation.
smoke() {
  local expected=$1
  [[ $(g rev-parse HEAD) == "$expected" ]] || return 1
  g diff --quiet && g diff --cached --quiet || return 1
  sha256sum -c "$stage/font-checksums" >/dev/null || return 1
  [[ $(docker inspect --format '{{.State.Health.Status}}' "$db") == healthy ]] || return 1
  docker compose run --rm --no-deps -T --pull never cli wp core is-installed >/dev/null 2>&1 || return 1
  docker compose run --rm --no-deps -T --pull never cli wp plugin is-active woocommerce >/dev/null 2>&1 || return 1
  docker compose run --rm --no-deps -T --pull never cli wp plugin is-active bakata-core >/dev/null 2>&1 || return 1
  docker compose run --rm --no-deps -T --pull never cli wp theme is-active bakata >/dev/null 2>&1 || return 1
  docker compose run --rm --no-deps -T --pull never cli wp eval 'if (wp_parse_url(home_url(),PHP_URL_HOST)!=="bakata.store" || !class_exists("WooCommerce")) { exit(1); } if (class_exists("Bakata\\Core\\Payments\\MercadoPagoWebhookRuntime") && \Bakata\Core\Payments\MercadoPagoWebhookRuntime::enabled()) { exit(1); }' >/dev/null 2>&1 || return 1
  [[ $(http) == 200 ]] || return 1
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
docker compose config --quiet
docker compose up -d --no-deps --pull never --wait --wait-timeout 90 wordpress >/dev/null 2>&1
smoke "$target"
echo "PRODUCTION_RC3_PASS $target"
printf '%s\n' "$target" > "$state/last-success"
mv -- "$state/in-progress" "$state/succeeded-$stamp"
trap 'rm -rf -- "$stage"' EXIT
echo "BACKUP_REF $(basename "$backup")"
