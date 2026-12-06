#!/usr/bin/env bash
# The only supported Compose lifecycle entry point for the active QA host.
set -Eeuo pipefail
umask 077

readonly ROOT=/opt/bakata-qa/candidate
readonly COMPOSE_DIR="$ROOT/infra/bqi-lightsail"
readonly COMPOSE_SOURCE="$COMPOSE_DIR/compose.yaml"
readonly MANIFEST="$COMPOSE_DIR/runtime-manifest.json"
readonly VALIDATOR="$ROOT/scripts/bqi-lightsail-validate.py"
readonly STORE_ENV=/etc/bakata-qa/store.env
readonly FIXTURES=/opt/bakata-qa/fixtures
readonly BACKUPS=/var/backups/bakata-qa
readonly PROJECT=bakata-lightsail-qa
readonly WP_CONTAINER=bakata-lightsail-qa-wordpress-1
readonly DB_CONTAINER=bakata-lightsail-qa-db-1
readonly QA_PRIVATE=bakata-lightsail-qa_qa_private
readonly QA_EGRESS=bakata-qa-egress
readonly APPROVAL_FLAG=BQI_QA_MP_SANDBOX_APPROVED
readonly WEBHOOK_APPROVAL_FLAG=BQI_QA_MP_WEBHOOK_APPROVED
readonly WEBHOOK_SECRET_FLAG=BQI_QA_MP_WEBHOOK_SECRET

ACTION=${1:-preflight}
BACKUP=
WEBHOOK_APPROVAL=0
COMPOSE_PATH=$COMPOSE_SOURCE
ROLLBACK_BACKUP=
ROLLBACK_ARMED=0

fail() {
    printf 'BQI Compose lifecycle rejected: %s\n' "$1" >&2
    exit 1
}

[[ $EUID == 0 ]] || fail 'run through sudo as root'
[[ $(hostname) == ip-172-26-4-126* ]] || fail 'wrong QA host'
ip -4 -o addr show | grep -Fq '172.26.4.126/' || fail 'expected QA host address is absent'
[[ $(realpath "$0") == "$ROOT/scripts/bqi-lightsail-compose.sh" ]] || fail 'script is not installed at the versioned QA path'
[[ $ACTION == preflight || $ACTION == deploy || $ACTION == rollback-check || $ACTION == rollback ]] \
    || fail 'usage: bqi-lightsail-compose.sh {preflight|deploy [--enable-webhook]|rollback-check BACKUP_DIR|rollback BACKUP_DIR}'
case $ACTION in
    preflight)
        [[ $# -le 1 ]] || fail 'preflight does not accept arguments'
        ;;
    deploy)
        [[ $# -le 2 ]] || fail 'deploy accepts at most --enable-webhook'
        if [[ ${2:-} == --enable-webhook ]]; then
            WEBHOOK_APPROVAL=1
        elif [[ -n ${2:-} ]]; then
            fail 'deploy accepts only the explicit --enable-webhook option'
        fi
        ;;
    rollback-check|rollback)
        [[ $# -eq 2 ]] || fail "$ACTION requires a root-only backup directory"
        BACKUP=$2
        ;;
esac

exec 9>/run/lock/bakata-lightsail-qa.lock
flock -n 9 || fail 'another QA lifecycle action holds the host lock'

sha256_lf() {
    python3 - "$1" <<'PY'
import hashlib
from pathlib import Path
import sys
data = Path(sys.argv[1]).read_bytes().replace(b"\r\n", b"\n")
print(hashlib.sha256(data).hexdigest())
PY
}

raw_sha256() {
    sha256sum "$1" | awk '{print $1}'
}

manifest_value() {
    python3 - "$MANIFEST" "$1" "$2" <<'PY'
import json
import sys
with open(sys.argv[1], encoding="utf-8") as stream:
    manifest = json.load(stream)
print(manifest[sys.argv[2]][sys.argv[3]])
PY
}

secure_path() {
    local path=$1 kind=$2 mode owner
    [[ ! -L $path ]] || fail "symlink forbidden: $path"
    [[ $(realpath -e "$path") == "$path" ]] || fail "path must be canonical: $path"
    if [[ $kind == dir ]]; then
        [[ -d $path ]] || fail "directory missing: $path"
    else
        [[ -f $path ]] || fail "file missing: $path"
    fi
    owner=$(stat -c '%u' "$path")
    mode=$(stat -c '%a' "$path")
    [[ $owner == 0 ]] || fail "path must be root-owned: $path"
    (( (8#$mode & 0022) == 0 )) || fail "group/world writable path: $path"
}

load_manifest() {
    [[ -f $MANIFEST && ! -L $MANIFEST ]] || fail 'runtime manifest is missing or a symlink'
    secure_path "$MANIFEST" file

    local key file actual desired rollback
    for key in compose qa_guard cart_batch_helper; do
        case $key in
            compose) file=$COMPOSE_SOURCE ;;
            qa_guard) file="$COMPOSE_DIR/mu-plugins/qa-guard.php" ;;
            cart_batch_helper) file="$COMPOSE_DIR/mu-plugins/00-qa-cart-remove-batch.php" ;;
        esac
        secure_path "$file" file
        actual=$(sha256_lf "$file")
        desired=$(manifest_value source_sha256 "$key")
        rollback=$(manifest_value rollback_sha256 "$key")
        [[ $actual == "$desired" || $actual == "$rollback" ]] \
            || fail "source hash mismatch: $key"
        if [[ $ACTION == deploy ]]; then
            [[ $actual == "$desired" ]] || fail "deploy requires the desired source hash: $key"
        fi
    done

    for key in compose_wrapper validator; do
        case $key in
            compose_wrapper) file="$ROOT/scripts/bqi-lightsail-compose.sh" ;;
            validator) file=$VALIDATOR ;;
        esac
        secure_path "$file" file
        actual=$(sha256_lf "$file")
        desired=$(manifest_value source_sha256 "$key")
        [[ $actual == "$desired" ]] || fail "tool hash mismatch: $key"
    done
}

compose() {
    local approval=$1 webhook_approval=$2
    local -a webhook_secret_override=()
    shift 2
    [[ $approval == 0 || $approval == 1 ]] || fail 'invalid explicit QA approval value'
    [[ $webhook_approval == 0 || $webhook_approval == 1 ]] || fail 'invalid explicit webhook approval value'
    if [[ $webhook_approval == 0 ]]; then
        webhook_secret_override+=("$WEBHOOK_SECRET_FLAG=")
    fi

    # Isolated env: Compose never depends on exports left by another session.
    env -i \
        PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
        HOME=/root \
        QA_FIXTURES_DIR="$FIXTURES" \
        "$APPROVAL_FLAG=$approval" \
        "$WEBHOOK_APPROVAL_FLAG=$webhook_approval" \
        "${webhook_secret_override[@]}" \
        docker compose \
            --project-name "$PROJECT" \
            --project-directory "$COMPOSE_DIR" \
            --env-file "$STORE_ENV" \
            --file "$COMPOSE_PATH" \
            "$@"
}

validate_env_and_paths() {
    secure_path /etc/bakata-qa dir
    secure_path "$STORE_ENV" file
    [[ $(stat -c '%a' "$STORE_ENV") == 600 ]] || fail 'store.env must be mode 0600'
    secure_path "$ROOT" dir
    secure_path "$COMPOSE_DIR" dir
    secure_path "$COMPOSE_SOURCE" file
    secure_path "$FIXTURES" dir
    secure_path "$BACKUPS" dir
    secure_path "$VALIDATOR" file

    local variable
    for variable in DB_NAME DB_USER DB_PASSWORD DB_ROOT_PASSWORD WP_ADMIN_USER WP_ADMIN_EMAIL WP_ADMIN_PASSWORD; do
        grep -Eq "^[[:space:]]*${variable}[[:space:]]*=" "$STORE_ENV" \
            || fail "required Compose variable is absent: $variable"
    done
    ! grep -Eq "^[[:space:]]*(${APPROVAL_FLAG}|${WEBHOOK_APPROVAL_FLAG})[[:space:]]*=" "$STORE_ENV" \
        || fail 'explicit approval flags must not be persisted in store.env'
}

validate_host_routes_and_networks() {
    python3 - "$QA_PRIVATE" <<'PY'
import ipaddress,sys
import json
import subprocess

qa=ipaddress.ip_network("172.29.240.0/24")
name=sys.argv[1]
network=json.loads(subprocess.check_output(
    ["docker","network","inspect",name],text=True
))[0]
if network.get("Driver") != "bridge" or network.get("Internal") is not True:
    raise SystemExit("private QA network is not the expected internal bridge")
configs=network.get("IPAM",{}).get("Config",[])
if len(configs) != 1 or configs[0].get("Subnet") != str(qa):
    raise SystemExit("private QA network subnet differs from the expected subnet")
bridge=network.get("Options",{}).get("com.docker.network.bridge.name") or (
    "br-"+network["Id"][:12]
)
routes=[]
for line in subprocess.check_output(["ip","-4","route"],text=True).splitlines():
    fields=line.split()
    if not fields or fields[0] == "default":
        continue
    route=ipaddress.ip_network(fields[0],strict=False)
    if qa.overlaps(route):
        if route != qa or "dev" not in fields or fields[fields.index("dev")+1] != bridge:
            raise SystemExit("unexpected host route overlaps the QA private subnet")
        routes.append(route)
if len(routes) > 1:
    raise SystemExit("duplicate host routes overlap the QA private subnet")
PY
    [[ $(docker network ls --filter "name=^${QA_EGRESS}$" -q | wc -l) == 1 ]] \
        || fail 'authorized external egress network must exist exactly once'
    [[ $(docker network inspect "$QA_EGRESS" --format '{{.Driver}} {{.Internal}}') == 'bridge false' ]] \
        || fail 'egress network must remain the existing non-internal bridge'
    [[ $(docker network inspect "$QA_PRIVATE" --format '{{.Driver}} {{.Internal}}') == 'bridge true' ]] \
        || fail 'private QA network must remain internal'
}

runtime_snapshot() {
    python3 - "$WP_CONTAINER" "$DB_CONTAINER" "$QA_PRIVATE" "$QA_EGRESS" \
        "$(manifest_value images wordpress)" "$(manifest_value images db)" <<'PY'
import json
import subprocess
import sys

def inspect(name):
    raw = subprocess.check_output(["docker", "inspect", name], text=True)
    return json.loads(raw)[0]

wp = inspect(sys.argv[1])
db = inspect(sys.argv[2])
private, egress = sys.argv[3:5]
expected_wp_image, expected_db_image = sys.argv[5:7]
assert wp["State"]["Running"] and wp["Config"]["Image"] == expected_wp_image
assert db["State"]["Running"] and db["State"].get("Health", {}).get("Status") == "healthy"
assert db["Config"]["Image"] == expected_db_image
assert not wp["HostConfig"].get("PortBindings") and not db["HostConfig"].get("PortBindings")
wp_networks = wp["NetworkSettings"]["Networks"]
db_networks = db["NetworkSettings"]["Networks"]
assert set(wp_networks) == {private, egress}
assert set(db_networks) == {private}
assert wp_networks[egress].get("GwPriority", 0) == 1
wp_volume = next(m["Name"] for m in wp["Mounts"] if m["Destination"] == "/var/www/html")
db_volume = next(m["Name"] for m in db["Mounts"] if m["Destination"] == "/var/lib/mysql")
assert wp_volume == "bakata-lightsail-qa_wp_data"
assert db_volume == "bakata-lightsail-qa_db_data"
result = {
    "wp_id": wp["Id"],
    "db_id": db["Id"],
    "wp_volume": wp_volume,
    "db_volume": db_volume,
    "wp_networks": {k: {"id": v["NetworkID"], "gw": v.get("GwPriority", 0)} for k,v in wp_networks.items()},
    "db_networks": {k: v["NetworkID"] for k,v in db_networks.items()},
}
print(json.dumps(result, sort_keys=True))
PY
}

rollback_baseline() {
    python3 - "$WP_CONTAINER" "$DB_CONTAINER" "$QA_PRIVATE" "$QA_EGRESS" <<'PY'
import json
import subprocess
import sys

wp_name, db_name, private, egress = sys.argv[1:]
def inspect(name):
    return json.loads(subprocess.check_output(["docker", "inspect", name], text=True))[0]

db = inspect(db_name)
assert db["State"]["Running"] and db["State"].get("Health", {}).get("Status") == "healthy"
wp = None
try:
    wp = inspect(wp_name)
except subprocess.CalledProcessError:
    pass
def volume(container, target, expected):
    if container is None:
        subprocess.check_call(["docker", "volume", "inspect", expected], stdout=subprocess.DEVNULL)
        return expected
    name = next((m.get("Name") for m in container["Mounts"] if m["Destination"] == target), None)
    assert name == expected
    return name

db_networks = db["NetworkSettings"]["Networks"]
assert set(db_networks) == {private}
result = {
    "wp_id": wp["Id"] if wp else "missing",
    "db_id": db["Id"],
    "wp_volume": volume(wp, "/var/www/html", "bakata-lightsail-qa_wp_data"),
    "db_volume": volume(db, "/var/lib/mysql", "bakata-lightsail-qa_db_data"),
    "wp_networks": {
        k: {"id": v["NetworkID"], "gw": v.get("GwPriority", 0)}
        for k, v in (wp["NetworkSettings"]["Networks"].items() if wp else [])
    },
    "db_networks": {k: v["NetworkID"] for k, v in db_networks.items()},
}
print(json.dumps(result, sort_keys=True))
PY
}

validate_runtime_safety() {
    runtime_snapshot >/dev/null || fail 'active QA container scope/image/network preflight failed'
    local anonymous
    anonymous=$(curl --noproxy '*' --resolve qa.bakata.store:443:127.0.0.1 \
        --silent --show-error --output /dev/null --write-out '%{http_code}' \
        --max-time 15 https://qa.bakata.store/)
    [[ $anonymous == 401 ]] || fail 'unauthenticated QA homepage must remain Basic-Auth protected'
    docker exec "$WP_CONTAINER" php -r '
        $s=@stream_socket_client("tcp://169.254.169.254:80",$e,$m,2);
        if ($s !== false) { fclose($s); exit(1); }
    ' || fail 'metadata endpoint is reachable from WordPress'
}

prepare_compose() {
    local approval=$1
    local file=${2:-$COMPOSE_SOURCE}
    local verify_runtime=${3:-yes}
    local webhook_approval=${4:-0}
    COMPOSE_PATH=$file

    validate_env_and_paths
    load_manifest
    validate_host_routes_and_networks

    compose "$approval" "$webhook_approval" config --quiet
    compose "$approval" "$webhook_approval" --profile bootstrap config --quiet
    local default_services bootstrap_services
    default_services=$(compose "$approval" "$webhook_approval" config --services | sort)
    bootstrap_services=$(compose "$approval" "$webhook_approval" --profile bootstrap config --services | sort)
    [[ $default_services == $'db\nwordpress' ]] || fail 'unexpected default Compose services'
    [[ $bootstrap_services == $'cli\ndb\nwordpress' ]] || fail 'bootstrap profile is missing or has unexpected services'
    compose 0 0 --profile bootstrap config --format json \
        | python3 "$VALIDATOR" --root "$ROOT" --fixtures "$FIXTURES" \
            --lifecycle --webhook-approval 0 >/dev/null
    compose "$approval" "$webhook_approval" --profile bootstrap config --format json \
        | python3 "$VALIDATOR" --root "$ROOT" --fixtures "$FIXTURES" \
            --lifecycle --webhook-approval "$webhook_approval" >/dev/null

    if [[ $verify_runtime == yes ]]; then
        validate_runtime_safety
    elif [[ $verify_runtime != no ]]; then
        fail 'invalid runtime-preflight mode'
    fi
    printf 'preflight=PASS approval=%s compose_sha256_lf=%s guard_sha256_lf=%s helper_sha256_lf=%s\n' \
        "$approval" \
        "$(sha256_lf "$file")" \
        "$(sha256_lf "$COMPOSE_DIR/mu-plugins/qa-guard.php")" \
        "$(sha256_lf "$COMPOSE_DIR/mu-plugins/00-qa-cart-remove-batch.php")"
}

validate_backup() {
    local directory=$1 key file expected rollback actual
    [[ $directory == "$BACKUPS/"* && ! -L $directory && -d $directory ]] \
        || fail 'backup must be a real directory under /var/backups/bakata-qa'
    [[ $(realpath "$directory") == "$directory" ]] || fail 'backup path must be canonical'
    [[ $(stat -c '%u:%a' "$directory") == 0:700 ]] || fail 'backup directory must be root:root mode 0700'
    for key in compose qa_guard cart_batch_helper; do
        case $key in
            compose) file="$directory/compose.yaml" ;;
            qa_guard) file="$directory/qa-guard.php" ;;
            cart_batch_helper) file="$directory/00-qa-cart-remove-batch.php" ;;
        esac
        secure_path "$file" file
        [[ $(stat -c '%a' "$file") == 600 ]] || fail "backup file must be mode 0600: $key"
        expected=$(manifest_value source_sha256 "$key")
        rollback=$(manifest_value rollback_sha256 "$key")
        actual=$(sha256_lf "$file")
        [[ $actual == "$expected" || $actual == "$rollback" ]] \
            || fail "rollback backup hash mismatch: $key"
    done
    secure_path "$directory/preflight.txt" file
    [[ $(stat -c '%a' "$directory/preflight.txt") == 600 ]] || fail 'backup preflight record must be mode 0600'
    secure_path "$directory/runtime.json" file
    [[ $(stat -c '%a' "$directory/runtime.json") == 600 ]] || fail 'backup runtime snapshot must be mode 0600'
    python3 - "$directory/runtime.json" <<'PY'
import json,sys
snapshot=json.load(open(sys.argv[1],encoding="utf-8"))
required={"wp_id","db_id","wp_volume","db_volume","wp_networks","db_networks"}
assert set(snapshot) == required
PY
}

install_backup_sources() {
    local directory=$1
    install -o root -g root -m 0644 "$directory/compose.yaml" "$COMPOSE_SOURCE"
    install -o root -g root -m 0644 "$directory/qa-guard.php" "$COMPOSE_DIR/mu-plugins/qa-guard.php"
    install -o root -g root -m 0644 "$directory/00-qa-cart-remove-batch.php" \
        "$COMPOSE_DIR/mu-plugins/00-qa-cart-remove-batch.php"
}

rollback_from_backup() {
    local directory=$1 before after
    validate_backup "$directory"
    prepare_compose 0 "$directory/compose.yaml" no
    before=$(rollback_baseline) || fail 'unable to capture pre-rollback DB/volume identity'

    install_backup_sources "$directory"
    prepare_compose 0 "$COMPOSE_SOURCE" no
    env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root \
        QA_FIXTURES_DIR="$FIXTURES" "$APPROVAL_FLAG=0" "$WEBHOOK_APPROVAL_FLAG=0" \
        "$WEBHOOK_SECRET_FLAG=" \
        docker compose --project-name "$PROJECT" --project-directory "$COMPOSE_DIR" \
            --env-file "$STORE_ENV" --file "$COMPOSE_SOURCE" \
            up -d --no-deps --force-recreate --wait --wait-timeout 120 wordpress
    after=$(runtime_snapshot) || fail 'unable to capture post-rollback runtime identity'
    python3 - "$before" "$after" <<'PY'
import json,sys
b,a=map(json.loads,sys.argv[1:3])
assert b["db_id"] == a["db_id"] and b["db_volume"] == a["db_volume"]
assert b["wp_volume"] == a["wp_volume"]
assert b["db_networks"] == a["db_networks"]
assert a["wp_id"] != "missing" and (b["wp_id"] == "missing" or b["wp_id"] != a["wp_id"])
PY
    docker exec "$WP_CONTAINER" sh -c \
        'test "$BQI_QA_MP_SANDBOX_APPROVED" = 0 && test "${BQI_QA_MP_WEBHOOK_APPROVED:-0}" = 0' \
        || fail 'rollback did not recreate WordPress fail-closed'
    validate_runtime_safety
    printf 'rollback=PASS backup=%s approvals=0 db_and_networks_preserved=yes egress_persisted=yes\n' "$directory"
}

create_backup() {
    local snapshot=$1 directory
    directory=$(mktemp -d "$BACKUPS/bqi-compose-${ACTION}-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
    install -o root -g root -m 0600 "$COMPOSE_SOURCE" "$directory/compose.yaml"
    install -o root -g root -m 0600 "$COMPOSE_DIR/mu-plugins/qa-guard.php" "$directory/qa-guard.php"
    install -o root -g root -m 0600 "$COMPOSE_DIR/mu-plugins/00-qa-cart-remove-batch.php" \
        "$directory/00-qa-cart-remove-batch.php"
    {
        printf 'source_commit=%s\n' "$(git -C "$ROOT" rev-parse HEAD 2>/dev/null || echo unavailable)"
        printf 'preflight_approval=1\n'
        printf 'compose_sha256_lf=%s\ncompose_sha256_raw=%s\n' \
            "$(sha256_lf "$COMPOSE_SOURCE")" "$(raw_sha256 "$COMPOSE_SOURCE")"
        printf 'guard_sha256_lf=%s\nguard_sha256_raw=%s\n' \
            "$(sha256_lf "$COMPOSE_DIR/mu-plugins/qa-guard.php")" \
            "$(raw_sha256 "$COMPOSE_DIR/mu-plugins/qa-guard.php")"
        printf 'helper_sha256_lf=%s\n' "$(sha256_lf "$COMPOSE_DIR/mu-plugins/00-qa-cart-remove-batch.php")"
        printf 'manifest_sha256_lf=%s\n' "$(sha256_lf "$MANIFEST")"
        printf 'wrapper_sha256_lf=%s\n' "$(sha256_lf "$ROOT/scripts/bqi-lightsail-compose.sh")"
        printf 'runtime_before=%s\n' "$snapshot"
    } > "$directory/preflight.txt"
    chmod 0600 "$directory/preflight.txt"
    printf '%s\n' "$snapshot" > "$directory/runtime.json"
    chmod 0600 "$directory/runtime.json"
    printf '%s\n' "$directory"
}

deploy() {
    local before after backup
    local -a webhook_secret_override=()
    if [[ $WEBHOOK_APPROVAL == 0 ]]; then
        webhook_secret_override+=("$WEBHOOK_SECRET_FLAG=")
    fi
    prepare_compose 1 "$COMPOSE_SOURCE" yes "$WEBHOOK_APPROVAL"
    [[ $(sha256_lf "$COMPOSE_DIR/mu-plugins/qa-guard.php") == "$(manifest_value source_sha256 qa_guard)" ]] \
        || fail 'deploy requires the desired QA Guard source'
    before=$(runtime_snapshot) || fail 'unable to capture pre-deploy runtime identity'
    backup=$(create_backup "$before")
    validate_backup "$backup"
    prepare_compose 0 "$backup/compose.yaml"
    prepare_compose 1 "$COMPOSE_SOURCE" yes "$WEBHOOK_APPROVAL"
    ROLLBACK_BACKUP=$backup
    ROLLBACK_ARMED=1

    env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root \
        QA_FIXTURES_DIR="$FIXTURES" "$APPROVAL_FLAG=1" "$WEBHOOK_APPROVAL_FLAG=$WEBHOOK_APPROVAL" \
        "${webhook_secret_override[@]}" \
        docker compose --project-name "$PROJECT" --project-directory "$COMPOSE_DIR" \
            --env-file "$STORE_ENV" --file "$COMPOSE_SOURCE" \
            up -d --no-deps --force-recreate --wait --wait-timeout 120 wordpress

    after=$(runtime_snapshot) || fail 'unable to capture post-deploy runtime identity'
    python3 - "$before" "$after" <<'PY'
import json,sys
b,a=map(json.loads,sys.argv[1:3])
assert b["db_id"] == a["db_id"] and b["db_volume"] == a["db_volume"]
assert b["wp_volume"] == a["wp_volume"] and b["wp_networks"] == a["wp_networks"]
assert b["db_networks"] == a["db_networks"] and b["wp_id"] != a["wp_id"]
PY
    docker exec "$WP_CONTAINER" sh -c \
        'test "$BQI_QA_MP_SANDBOX_APPROVED" = 1 && test "$BQI_QA_MP_WEBHOOK_APPROVED" = "$1"' \
        sh "$WEBHOOK_APPROVAL" \
        || fail 'explicit approval state is missing from the new WordPress process'
    validate_runtime_safety
    {
        printf 'deployment=PASS\n'
        printf 'runtime_after=%s\n' "$after"
        printf 'approval=1\n'
        printf 'webhook_approval=%s\n' "$WEBHOOK_APPROVAL"
        printf 'postflight_utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    } > "$backup/postflight.txt"
    chmod 0600 "$backup/postflight.txt"
    ROLLBACK_ARMED=0
    printf 'deploy=PASS backup=%s wp_recreated=yes db_and_networks_preserved=yes approvals_not_persisted=yes egress_persisted=yes\n' "$backup"
}

on_exit() {
    local status=$?
    trap - EXIT
    if (( status != 0 && ROLLBACK_ARMED == 1 )); then
        printf 'deploy=FAILED; attempting the same preflighted rollback procedure\n' >&2
        if rollback_from_backup "$ROLLBACK_BACKUP"; then
            printf 'automatic_rollback=PASS\n' >&2
        else
            printf 'automatic_rollback=FAILED; inspect root-only backup %s\n' "$ROLLBACK_BACKUP" >&2
        fi
    fi
    exit "$status"
}

case $ACTION in
    preflight)
        prepare_compose 0
        ;;
    deploy)
        trap on_exit EXIT
        deploy
        ;;
    rollback-check)
        prepare_compose 0 "$COMPOSE_SOURCE" no
        validate_backup "$BACKUP"
        prepare_compose 0 "$BACKUP/compose.yaml" no
        printf 'rollback_preflight=PASS backup=%s\n' "$BACKUP"
        ;;
    rollback)
        rollback_from_backup "$BACKUP"
        ;;
esac
