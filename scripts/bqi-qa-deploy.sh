#!/usr/bin/env bash
set -euo pipefail
source /usr/local/lib/bqi/bqi-qa-ops-lib.sh
bqi_require_host
sha=${1:-}
[[ "$sha" =~ ^[0-9a-f]{40}$ ]] || { echo 'Expected full commit SHA.' >&2; exit 2; }
bqi_acquire_lock
bqi_backup_locked
backup=$BQI_LAST_BACKUP
previous=$(git -C "$BQI_ROOT" rev-parse HEAD)

deploy_candidate() {
  git -C "$BQI_ROOT" fetch --no-tags origin "$sha" || return $?
  git -C "$BQI_ROOT" cat-file -e "$sha^{commit}" || return $?
  git -C "$BQI_ROOT" merge-base --is-ancestor "$sha" origin/main || return $?
  bqi_compose stop --timeout 30 wordpress db || return $?
  git -C "$BQI_ROOT" checkout --detach "$sha" || return $?
  [[ "$(git -C "$BQI_ROOT" rev-parse HEAD)" == "$sha" ]] || return 1
  [[ ! -e "$BQI_ROOT/.env" || -L "$BQI_ROOT/.env" ]] || {
    echo 'Refusing to overwrite a non-symlink repository .env.' >&2
    return 1
  }
  ln -sfn "$BQI_ENV" "$BQI_ROOT/.env"
  export COMPOSE_FILE="$BQI_ROOT/infra/bqi/compose.yaml"
  export COMPOSE_ENV_FILES="$BQI_ENV"
  export COMPOSE_PROJECT_NAME=bakata-bqi-qa
  docker compose -f "$COMPOSE_FILE" --env-file "$BQI_ENV" config --quiet || return $?
  docker compose -f "$COMPOSE_FILE" --env-file "$BQI_ENV" build cli || return $?
  docker compose -f "$COMPOSE_FILE" --env-file "$BQI_ENV" up -d --wait --wait-timeout 180 db wordpress || return $?
  bash "$BQI_ROOT/scripts/bootstrap.sh" || return $?
  bqi_compose exec -T wordpress php -r '
    require "/var/www/html/wp-load.php";
    if (wp_get_environment_type() !== "staging") { exit(2); }
  ' || return $?
  curl --fail --silent --show-error --max-time 15 http://127.0.0.1:8080/wp-login.php >/dev/null || return $?
  install -d -o root -g root -m 0755 /usr/local/lib/bqi
  install -o root -g root -m 0755 "$BQI_ROOT/scripts/bqi-qa-ops-lib.sh" /usr/local/lib/bqi/bqi-qa-ops-lib.sh
  install -o root -g root -m 0755 "$BQI_ROOT/scripts/bqi-qa-backup.sh" /usr/local/sbin/bqi-qa-backup
  install -o root -g root -m 0755 "$BQI_ROOT/scripts/bqi-qa-safe-stop.sh" /usr/local/lib/bqi/bqi-qa-safe-stop.sh
  install -o root -g root -m 0755 "$BQI_ROOT/scripts/bqi-qa-deploy.sh" /usr/local/sbin/bqi-qa-deploy
  install -o root -g root -m 0644 "$BQI_ROOT/infra/bqi/bqi-qa-compose.service" \
    /etc/systemd/system/bqi-qa-compose.service
  systemctl daemon-reload || return $?
  systemctl enable bqi-qa-compose.service || return $?
}

if deploy_candidate; then
  printf 'BQI QA deployed verified SHA %s; no payment/provider plugin is activated.\n' "$sha"
else
  deploy_status=$?
  echo "Candidate deploy failed (status $deploy_status); restoring last verified snapshot." >&2
  git -C "$BQI_ROOT" checkout --detach "$previous"
  if bqi_restore_locked "$backup"; then
    echo "Rollback verified; original SHA restored: $previous" >&2
  else
    echo 'Rollback/health check failed; no further deploy will be attempted.' >&2
    return_code=1
    exit "$return_code"
  fi
  exit "$deploy_status"
fi
