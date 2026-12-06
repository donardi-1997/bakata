#!/usr/bin/env bash
# Shared QA-only locking and verified-backup routines. Run as root.
set -euo pipefail

BQI_ROOT=/opt/bqi/qa/repo
BQI_ENV=/etc/bqi/qa.env
BQI_LOCK=/run/lock/bqi-qa-ops.lock
BQI_BACKUP_ROOT=/var/backups/bqi-qa
BQI_LAST_BACKUP=
BQI_LAST_BACKUP_PREFIX=

bqi_require_host() {
  [[ $EUID == 0 ]] || { echo 'BQI operation requires root.' >&2; return 1; }
  [[ -r /var/lib/bqi/stack.env ]] || { echo 'Missing BQI stack identity.' >&2; return 1; }
  grep -qx 'environment=qa' /var/lib/bqi/stack.env || { echo 'Refusing non-QA host.' >&2; return 1; }
  [[ -d "$BQI_ROOT/.git" && -r "$BQI_ENV" ]] || { echo 'BQI QA checkout or environment missing.' >&2; return 1; }
}

bqi_acquire_lock() {
  install -d -o root -g root -m 0755 /run/lock
  exec 9>"$BQI_LOCK"
  if ! flock -n 9; then
    echo 'Another QA deploy, backup, or stop owns the operation lock.' >&2
    return 75
  fi
}

bqi_compose() {
  (
    cd "$BQI_ROOT"
    export COMPOSE_FILE="$BQI_ROOT/infra/bqi/compose.yaml"
    export COMPOSE_ENV_FILES="$BQI_ENV"
    export COMPOSE_PROJECT_NAME=bakata-bqi-qa
    docker compose "$@"
  )
}

bqi_backup_locked() {
  local stamp stage bucket prefix file verify_dir
  install -d -o root -g root -m 0700 "$BQI_BACKUP_ROOT"
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  stage=$(mktemp -d "$BQI_BACKUP_ROOT/.partial.XXXXXXXX")
  trap 'rm -rf -- "$stage"' RETURN

  (
    cd "$BQI_ROOT"
    export COMPOSE_FILE="$BQI_ROOT/infra/bqi/compose.yaml"
    export COMPOSE_ENV_FILES="$BQI_ENV"
    export COMPOSE_PROJECT_NAME=bakata-bqi-qa
    bash scripts/consistent-compose-snapshot.sh "$stage" 9>&9
  )
  git -C "$BQI_ROOT" rev-parse HEAD > "$stage/git-commit"
  dpkg-query -W -f='${Package}\t${Version}\n' docker.io docker-compose-v2 nginx certbot ufw awscli \
    > "$stage/host-package-versions.tsv"
  (
    cd "$stage"
    sha256sum database.sql.gz wordpress.tar.gz git-commit host-package-versions.tsv > SHA256SUMS
    sha256sum -c SHA256SUMS
  )
  local final="$BQI_BACKUP_ROOT/backup-$stamp"
  mv -- "$stage" "$final"
  trap - RETURN

  bucket=$(sed -n 's/^backup_bucket=//p' /var/lib/bqi/stack.env)
  [[ "$bucket" =~ ^bakata-qa-backups-[0-9]{12}-us-east-1$ ]] || {
    echo 'Unexpected QA backup bucket identity.' >&2
    return 1
  }
  prefix="s3://${bucket}/qa/backups/${stamp}"
  for file in database.sql.gz wordpress.tar.gz git-commit host-package-versions.tsv; do
    aws s3 cp "$final/$file" "$prefix/$file" --only-show-errors --sse AES256
  done
  aws s3 cp "$final/SHA256SUMS" "$prefix/SHA256SUMS" --only-show-errors --sse AES256

  verify_dir=$(mktemp -d /run/bqi-qa-verify.XXXXXXXX)
  trap 'rm -rf -- "$verify_dir"' RETURN
  aws s3 cp "$prefix/" "$verify_dir/" --recursive --only-show-errors
  (
    cd "$verify_dir"
    sha256sum -c SHA256SUMS
    gzip -t database.sql.gz
    tar -tzf wordpress.tar.gz >/dev/null
  )
  trap - RETURN
  find "$BQI_BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d \
    -regextype posix-extended \
    -regex "$BQI_BACKUP_ROOT/backup-[0-9]{8}T[0-9]{6}Z" \
    -mmin +10080 -exec rm -rf -- {} +
  BQI_LAST_BACKUP="$final"
  BQI_LAST_BACKUP_PREFIX="$prefix"
  echo "Verified isolated QA backup: $prefix"
}

bqi_restore_locked() {
  local snapshot=${1:-}
  [[ "$snapshot" =~ ^/var/backups/bqi-qa/backup-[0-9]{8}T[0-9]{6}Z$ ]] || {
    echo 'Restore path must be one owned BQI QA backup directory.' >&2
    return 2
  }
  [[ -d "$snapshot" && -f "$snapshot/SHA256SUMS" ]] || {
    echo 'Verified QA backup directory or manifest is missing.' >&2
    return 1
  }
  (
    cd "$snapshot"
    sha256sum -c SHA256SUMS
    gzip -t database.sql.gz
    tar -tzf wordpress.tar.gz >/dev/null
  )

  # Stop all writers before replacing the two QA-only data volumes.
  bqi_compose stop --timeout 30 wordpress || true
  bqi_compose up -d db
  # Source values are root-only and generated for this QA stack. Reject unsafe
  # schema identifiers before composing SQL text.
  set -a
  . "$BQI_ENV"
  set +a
  [[ "${DB_NAME:-}" =~ ^[A-Za-z0-9_]{1,64}$ ]] || {
    echo 'Invalid isolated QA database name.' >&2
    return 1
  }
  bqi_compose exec -T db sh -ec '
    export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"
    mariadb --user=root -e "DROP DATABASE IF EXISTS \`$MARIADB_DATABASE\`; CREATE DATABASE \`$MARIADB_DATABASE\`"
  '
  gzip -dc "$snapshot/database.sql.gz" | bqi_compose exec -T db sh -ec '
    export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"
    exec mariadb --user=root
  '

  bqi_compose run --rm -T --no-deps --user 0:0 --entrypoint sh wordpress -ec '
    find /var/www/html -mindepth 1 -maxdepth 1 ! -name wp-content -exec rm -rf -- {} +
    find /var/www/html/wp-content -mindepth 1 -maxdepth 1 \
      ! -name themes ! -name plugins ! -name mu-plugins -exec rm -rf -- {} +
  '
  bqi_compose run --rm -T -i --no-deps --user 0:0 --entrypoint tar wordpress \
    --exclude=./wp-content/themes/bakata \
    --exclude=./wp-content/plugins/bakata-core \
    --exclude=./wp-content/mu-plugins \
    -C /var/www/html -xzf - < "$snapshot/wordpress.tar.gz"
  bqi_compose up -d --wait --wait-timeout 180 db wordpress
  bqi_compose exec -T wordpress php -r '
    require "/var/www/html/wp-load.php";
    if (wp_get_environment_type() !== "staging") { exit(2); }
  '
  curl --fail --silent --show-error --max-time 15 http://127.0.0.1:8080/wp-login.php >/dev/null
  echo "Restored and health-checked isolated QA data from $snapshot"
}
