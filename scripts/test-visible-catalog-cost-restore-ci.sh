#!/usr/bin/env bash
# Only the existing disposable catalog-panel CI project; never a production restore.
set -euo pipefail
umask 077
[[ "$GITHUB_ACTIONS" == true && "$GITHUB_JOB" == catalog-panel ]]
[[ "$GITHUB_RUN_ID" =~ ^[1-9][0-9]*$ ]]
[[ "$COMPOSE_PROJECT_NAME" == "bci-$GITHUB_RUN_ID-catalog-panel" ]]
[[ -z "${DOCKER_HOST:-}" && -z "${DOCKER_CONTEXT:-}" && -z "${COMPOSE_FILE:-}" ]]
selection=${1:?Selection fixture required}
[[ -f "$selection" ]]
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
unset BAKATA_COST_RETURN_KEY_HEX
php -l scripts/test-visible-catalog-cost-restore-ci.php
code="$(tail -n +2 scripts/test-visible-catalog-cost-restore-ci.php)"
# The source read checks the fixture marker, DB name and exact binding.
docker compose run --rm --no-deps --pull never -T -e BAKATA_CI_FIXTURES=1 -e BAKATA_RESTORE_EXPECTED_DB=bakata cli wp eval "$code" < "$selection" > "$work/source.json"
# Full logical database dump preserves the catalog, request and WP user dependencies.
# No --databases: import into the distinct newly-created schema, not the source.
docker compose exec -T db sh -ec '
  test "$MARIADB_DATABASE" = bakata
  test "$MARIADB_USER" = bakata
  export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"
  exec mariadb-dump --user=root --single-transaction --quick --skip-lock-tables bakata
' > "$work/database.sql"
test -s "$work/database.sql"
# Refuse schema-switching statements before import. Source is synthetic only.
if grep -Ei '^[[:space:]]*(USE[[:space:]]|CREATE[[:space:]]+DATABASE[[:space:]]|DROP[[:space:]]+DATABASE[[:space:]])' "$work/database.sql" >/dev/null; then
  echo 'Unexpected database directive in fixture dump' >&2; exit 1
fi
# CREATE (not IF NOT EXISTS) refuses a pre-existing restore target.
docker compose exec -T db sh -ec '
  test "$MARIADB_DATABASE" = bakata
  test "$MARIADB_USER" = bakata
  export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"
  mariadb --user=root -e "CREATE DATABASE bakata_cost_restore_ci; GRANT ALL PRIVILEGES ON bakata_cost_restore_ci.* TO '\''bakata'\''@'\''%'\'';"
'
docker compose exec -T db sh -ec '
  export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"
  exec mariadb --user=root bakata_cost_restore_ci
' < "$work/database.sql"
docker compose exec -T db sh -ec '
  export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"
  exec mariadb-check --user=root --check bakata_cost_restore_ci
' > "$work/integrity.txt"
# Same application version and WordPress volume, distinct restored DB schema.
docker compose run --rm --no-deps --pull never -T -e BAKATA_CI_FIXTURES=1 -e WORDPRESS_DB_NAME=bakata_cost_restore_ci -e BAKATA_RESTORE_EXPECTED_DB=bakata_cost_restore_ci cli wp eval "$code" < "$selection" > "$work/restored.json"
docker compose run --rm --no-deps --pull never -T -e BAKATA_CI_FIXTURES=1 -e BAKATA_RESTORE_EXPECTED_DB=bakata cli wp eval "$code" < "$selection" > "$work/source-after.json"
python3 - "$work" <<'PY'
import json,sys
from pathlib import Path
root=Path(sys.argv[1])
def read(name):
    return json.loads((root/name).read_text())
source=read("source.json")
target=read("restored.json")
after=read("source-after.json")
assert source["database"]=="bakata" and target["database"]=="bakata_cost_restore_ci"
assert source==after,"Source ledger changed during drill"
assert {k:v for k,v in source.items() if k!="database"}=={k:v for k,v in target.items() if k!="database"},"Restored ledger mismatch"
assert source["revoked_hidden"] is True and source["expiry_hidden"] is True
assert len(source["tables"])==3
print("Observed economic ledger logical restore: three tables, exact digests, current results, revocation and source unchanged PASS")
PY
