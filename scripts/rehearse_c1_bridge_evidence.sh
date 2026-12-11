#!/usr/bin/env bash
# Disposable GitHub hosted runner only; never activate a production plugin.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
[[ $# == 2 && -d "$1" && -f "$2" ]]
repo=$(realpath "$1")
woo=$(realpath "$2")
tag="c1-custody-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
[[ $tag =~ ^c1-custody-[0-9]+-[0-9]+$ ]]
network="$tag-net"
wp="$tag-wp"
db="$tag-db"
wpvol="$tag-wpvol"
dbvol="$tag-dbvol"
for n in "$wp" "$db"; do ! docker container inspect "$n" >/dev/null 2>&1 || exit 2; done
for n in "$wpvol" "$dbvol"; do ! docker volume inspect "$n" >/dev/null 2>&1 || exit 2; done
! docker network inspect "$network" >/dev/null 2>&1 || exit 2
temp=$(mktemp -d)
chmod 755 "$temp"
cleanup() {
  docker rm -f "$wp" "$db" >/dev/null 2>&1 || true
  docker volume rm "$wpvol" "$dbvol" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
  rm -rf -- "$temp"
}
trap cleanup EXIT
cp "$woo" "$temp/woocommerce.zip"
cp "$repo/wp-content/plugins/bakata-core/src/Observability/C1SchedulerContainment.php" "$temp/containment.php"
cp "$repo/infra/ops-control/c1-first-release-bridge.php" "$temp/bridge.php"
cat >"$temp/fixture.php" <<'PHP'
<?php
// No provider traffic; verify the authentication branch of admin-ajax.
add_filter('pre_http_request', static fn() => new WP_Error('fixture-no-http','Fixture HTTP disabled'), PHP_INT_MAX);
add_action('wp_ajax_c1_fixture_auth', static function () {
    echo 'C1_AUTHENTICATED_FIXTURE'; exit;
});
PHP
cat >"$temp/legacy.php" <<'PHP'
<?php
/* Plugin Name: C1 synthetic core bootstrap */
defined('ABSPATH') || exit;
PHP
cat >"$temp/native.php" <<'PHP'
<?php
/* Plugin Name: C1 synthetic core bootstrap */
defined('ABSPATH') || exit;
require_once __DIR__ . '/src/Observability/C1SchedulerContainment.php';
\Bakata\Core\Observability\C1SchedulerContainment::register();
PHP
cat >"$temp/probe.php" <<'PHP'
<?php
if (!class_exists('WooCommerce') || !class_exists('ActionScheduler_AsyncRequest_QueueRunner')
    || !did_action('action_scheduler_init')) throw new RuntimeException('native AS unavailable');
$guard = \Bakata\Core\Observability\C1SchedulerContainment::class;
if (!class_exists($guard,false)) exit(2);
$origin = (new ReflectionClass($guard))->getFileName();
$expected = getenv('C1_EXPECTED_ORIGIN');
if ($origin !== $expected || hash_file('sha256',$origin)!=='b01094e9a84ef3a20ded8d76e8ff71b303d0529e042a3b092fa20671363dbb79') exit(3);
$flags=$guard::evidence();
if (count($flags)!==6 || in_array(false,$flags,true)) exit(4);
// The actual native queue gate must deny even if a due action exists.
$runner = new ActionScheduler_AsyncRequest_QueueRunner(ActionScheduler::store());
$allow = new ReflectionMethod($runner, 'allow');
$allow->setAccessible(true);
if (!ActionScheduler::store()->has_pending_actions_due() || $allow->invoke($runner)!==false) exit(5);
if (!is_plugin_active('bakata-core/bakata-core.php')) exit(6);
echo "C1_BRIDGE_EFFECTIVE_FLAGS PASS\n";
PHP
cat >"$temp/http.php" <<'PHP'
<?php
require '/var/www/html/wp-load.php';
$user = get_user_by('login','fixture_admin');
if (!$user || !user_can($user,'manage_options')) exit(2);
$expires=time()+600;
$token=WP_Session_Tokens::get_instance($user->ID)->create($expires);
$cookie=AUTH_COOKIE.'='.wp_generate_auth_cookie($user->ID,$expires,'auth',$token).'; '.
    LOGGED_IN_COOKIE.'='.wp_generate_auth_cookie($user->ID,$expires,'logged_in',$token);
function call_route(string $action, string $cookie=''): array {
    $headers="Content-Type: application/x-www-form-urlencoded\r\nHost: localhost\r\n";
    if ($cookie!=='') $headers.="Cookie: ".$cookie."\r\n";
    $context=stream_context_create(['http'=>['method'=>'POST','header'=>$headers,
        'content'=>'action='.$action,'ignore_errors'=>true,'timeout'=>15]]);
    $body=file_get_contents('http://127.0.0.1/wp-admin/admin-ajax.php',false,$context);
    return [$http_response_header[0]??'', $body];
}
try {
    [$status,$body]=call_route('c1_fixture_auth',$cookie);
    if (!str_contains($status,' 200 ') || $body!=='C1_AUTHENTICATED_FIXTURE') exit(3);
    foreach (['',$cookie] as $auth) {
        [$status,$body]=call_route('as_async_request_queue_runner',$auth);
        if (!str_contains($status,' 503 ') || !is_string($body) ||
            !str_contains($body,'Scheduler temporarily unavailable.')) exit(4);
    }
    echo "C1_BRIDGE_ANONYMOUS_AND_AUTHENTICATED_AJAX PASS\n";
} finally {
    WP_Session_Tokens::get_instance($user->ID)->destroy($token);
}
PHP
chmod 644 "$temp/"*
dbimage='mariadb@sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5'
wpimage='wordpress@sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5'
cliimage='wordpress@sha256:fc50189ac8d3256891d0d964f8d80cf62189eb6262f53c7fd8bfc40debd71029'
for image in "$dbimage" "$wpimage" "$cliimage"; do
  if ! docker image inspect "$image" >/dev/null 2>&1; then
    docker pull "$image" >/dev/null
  fi
  docker image inspect "$image" | python3 -c 'import json,sys; x=json.load(sys.stdin)[0]; assert x["Os"]=="linux" and x["Architecture"]=="amd64"; assert any(v.endswith("@"+sys.argv[1].split("@",1)[1]) for v in x["RepoDigests"])' "$image"
done
docker network create --internal "$network" >/dev/null
test "$(docker network inspect --format '{{.Internal}}' "$network")" = true
docker volume create "$wpvol" >/dev/null
docker volume create "$dbvol" >/dev/null
docker run -d --pull=never --name "$db" --network "$network" --network-alias db \
  -e MARIADB_DATABASE=fixture -e MARIADB_USER=fixture -e MARIADB_PASSWORD=ci-db-only \
  -e MARIADB_ROOT_PASSWORD=ci-root-only -v "$dbvol:/var/lib/mysql" "$dbimage" >/dev/null
common=(-e WORDPRESS_DB_HOST=db:3306 -e WORDPRESS_DB_NAME=fixture -e WORDPRESS_DB_USER=fixture \
  -e WORDPRESS_DB_PASSWORD=ci-db-only -e "WORDPRESS_CONFIG_EXTRA=define('DISABLE_WP_CRON',true); define('WP_HTTP_BLOCK_EXTERNAL',true);" \
  -v "$wpvol:/var/www/html" -v "$temp:/fixtures:ro")
docker run -d --pull=never --name "$wp" --network "$network" "${common[@]}" "$wpimage" >/dev/null
for i in $(seq 1 90); do
  if docker exec "$db" healthcheck.sh --connect --innodb_initialized >/dev/null 2>&1 &&
     docker exec "$wp" test -f /var/www/html/wp-config.php &&
     docker exec "$wp" test -f /var/www/html/wp-includes/version.php; then break; fi
  test "$i" -lt 90
  sleep 2
done
cli() {
  docker run --rm --pull=never --network "$network" --user 33:33 -e HOME=/tmp \
    -e C1_FIXTURE_CONTAINMENT="${C1_FIXTURE_CONTAINMENT:-0}" "${common[@]}" "$cliimage" wp "$@"
}
cli core install --url=http://localhost --title='C1 isolated fixture' --admin_user=fixture_admin \
  --admin_password=ci-fixture-only-password --admin_email=admin@example.invalid --skip-email

# Match observed ownership of the existing host without copying production data.
# Keep uploads independently writable; root and wp-content will be hardened.
docker exec "$wp" sh -ec '
  cd /var/www/html
  mkdir -p wp-content/mu-plugins wp-content/plugins/bakata-core wp-content/uploads
  cp /fixtures/fixture.php wp-content/mu-plugins/c1-fixture.php
  cp /fixtures/legacy.php wp-content/plugins/bakata-core/bakata-core.php
  chown 33:33 . wp-content wp-config.php wp-content/uploads
  chmod 0755 . wp-content wp-content/uploads
  chmod 0644 wp-config.php
  chown 0:0 wp-content/mu-plugins wp-content/mu-plugins/c1-fixture.php
  chmod 0755 wp-content/mu-plugins
  chmod 0644 wp-content/mu-plugins/c1-fixture.php
'
# Synthetic upload input, created without external dependencies.
python3 - "$temp/sample.png" <<'PY'
import struct,zlib,sys
def chunk(tag,data):
    return struct.pack(">I",len(data))+tag+data+struct.pack(">I",zlib.crc32(tag+data))
w=h=64
raw=b"".join(b"\x00"+b"\x40\x80\xc0"*w for _ in range(h))
open(sys.argv[1],"wb").write(b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",w,h,8,2,0,0,0))+chunk(b"IDAT",zlib.compress(raw))+chunk(b"IEND",b""))
PY
chmod 644 "$temp/sample.png"
cli plugin install /fixtures/woocommerce.zip
test "$(cli core version)" = 7.1.5
test "$(cli plugin get woocommerce --field=version)" = 11.3.1
cli plugin activate woocommerce bakata-core
# Establish the due action after enrollment, not on an unguarded runtime.
wp_id=$(docker inspect --format '{{.Id}}' "$wp")
db_id_before=$(docker inspect --format '{{.Id}}' "$db")
db_start_before=$(docker inspect --format '{{.State.StartedAt}}' "$db")
volume_path=$(docker volume inspect --format '{{.Mountpoint}}' "$wpvol")
test "$volume_path" = "/var/lib/docker/volumes/$wpvol/_data"
test "$(docker volume inspect --format '{{.Driver}}' "$wpvol")" = local
docker stop "$wp" >/dev/null
test "$(docker inspect --format '{{.State.Running}}' "$wp")" = false
# Exercise the exact candidate filesystem enrollment, NOT enroll_stopped()
# (which requires the actual PROD host, policy, journal, fence and backup).
sudo env PYTHONPATH="$repo/scripts" python3 -B - "$volume_path" "$temp" <<'PY'
import json,sys,stat
from pathlib import Path
import bakata_c1_bridge_enrollment as b
root=Path(sys.argv[1])
stage=Path(sys.argv[2])
assert root.parent.name.startswith("c1-custody-")
cfg=root/"wp-config.php"
mu=root/"wp-content/mu-plugins"
for path in (root,root/"wp-content",cfg):
    assert path.stat().st_uid==33 and path.stat().st_gid==33
assert mu.stat().st_uid==0
original=b.tree(mu)
assert original=={"c1-fixture.php":{"type":"file","sha256":b.sha((stage/"fixture.php").read_bytes())}}
cfg_before=cfg.read_bytes()
policy={"existing_mu":original,"config_sha256":b.sha(cfg_before),
        "loader_sha256":b.LOADER_SHA,"guard_sha256":b.GUARD_SHA}
# First stop after companion publication models an interrupted enrollment.
d=mu/b.COMPANION_DIR
d.mkdir(mode=0o755)
d.chmod(0o755)
b.publish(mu/b.GUARD,(stage/"containment.php").read_bytes(),b.GUARD_SHA)
try:
    b.inspect_layout(root,policy,installed=True)
except ValueError:
    pass
else:
    raise AssertionError("partial enrollment admitted")
# Resume with exact actual implementation, then repeat idempotently.
for _ in range(2):
    b.enroll_files(root,policy,(stage/"bridge.php").read_bytes(),(stage/"containment.php").read_bytes())
    assert b.inspect_layout(root,policy,installed=True)==b.expected_tree(policy)
assert cfg.read_bytes()==cfg_before
assert (root/"wp-content/uploads").stat().st_uid==33
(stage/"layout-policy.json").write_text(json.dumps(policy))
(stage/"layout-policy.json").chmod(0o644)
print("C1_BRIDGE_STOPPED_ENROLLMENT_AND_RESUME PASS")
PY
test "$(docker inspect --format '{{.State.Running}}' "$wp")" = false
docker start "$wp" >/dev/null
for i in $(seq 1 30); do
    if docker exec --user 33:33 "$wp" php -r '$s=@fsockopen("127.0.0.1",80,$errno,$errstr,1); if (!$s) exit(2); fclose($s);' >/dev/null 2>&1; then break; fi
    test "$i" -lt 30
    sleep 1
done
test "$(docker inspect --format '{{.Id}}' "$wp")" = "$wp_id"
test "$(docker inspect --format '{{.Id}}' "$db")" = "$db_id_before"
test "$(docker inspect --format '{{.State.StartedAt}}' "$db")" = "$db_start_before"
cli eval 'if (!as_schedule_single_action(time()-60,"bakata_c1_fixture_noop",[],"c1-proof",true)) exit(2);'
db_id=$(docker inspect --format '{{.Id}}' "$db")
db_started=$(docker inspect --format '{{.State.StartedAt}}' "$db")
bridge_pin=$(sha256sum "$temp/bridge.php" | cut -d' ' -f1)
companion=/var/www/html/wp-content/mu-plugins/bakata-c1-bridge/guard.php
native=/var/www/html/wp-content/plugins/bakata-core/src/Observability/C1SchedulerContainment.php
check_phase() {
    local phase=$1 expected=$2
    for i in $(seq 1 30); do
        if docker exec --user 33:33 "$wp" php -r '$s=@fsockopen("127.0.0.1",80,$errno,$errstr,1); if (!$s) exit(2); fclose($s);' >/dev/null 2>&1; then break; fi
        test "$i" -lt 30
        sleep 1
    done
    # Confirm the original database container remains running, and both
    # services are internal-only with no published ports.
    test "$(docker inspect --format '{{.Id}}' "$db")" = "$db_id"
    test "$(docker inspect --format '{{.State.StartedAt}}' "$db")" = "$db_started"
    test "$(docker inspect --format '{{.State.Running}}' "$db")" = true
    test "$(docker network inspect --format '{{.Internal}}' "$network")" = true
    test -z "$(docker port "$wp")"
    test -z "$(docker port "$db")"
    test "$(docker exec "$wp" sha256sum /var/www/html/wp-content/mu-plugins/000-bakata-c1-first-release.php | cut -d' ' -f1)" = "$bridge_pin"
    test "$(docker exec "$wp" sha256sum "$companion" | cut -d' ' -f1)" = b01094e9a84ef3a20ded8d76e8ff71b303d0529e042a3b092fa20671363dbb79
    docker exec --user 33:33 -e C1_EXPECTED_ORIGIN="$expected" "$wp" php -r 'require "/var/www/html/wp-load.php"; require_once "/var/www/html/wp-admin/includes/plugin.php"; require "/fixtures/probe.php";'
    local cron_rc=0 cron_output
    cron_output=$(docker exec --user 33:33 "$wp" php /var/www/html/wp-cron.php 2>&1) || cron_rc=$?
    test "$cron_rc" -eq 0 || test "$cron_rc" -eq 1
    case "$cron_output" in *"Scheduler temporarily unavailable."*) ;; *) exit 2;; esac
    echo "C1_BRIDGE_DIRECT_CRON PASS"
    docker exec --user 33:33 "$wp" php /fixtures/http.php
    PYTHONPATH="$repo/scripts" python3 -B - "$db_id" <<'PY'
import sys
from bakata_c1_live_collector import active_actions
assert active_actions(sys.argv[1],{"database":"fixture","prefix":"wp_"})==0
PY
    cli eval 'if (!as_next_scheduled_action("bakata_c1_fixture_noop",[],"c1-proof")) exit(2);'
    # Recheck real custody after every restart; do not accept a Docker
    # entrypoint that silently resets ownership.
    sudo env PYTHONPATH="$repo/scripts" python3 -B - "$volume_path" "$temp/layout-policy.json" <<'PY'
import json,sys
from pathlib import Path
import bakata_c1_bridge_enrollment as b
root=Path(sys.argv[1])
policy=json.loads(Path(sys.argv[2]).read_text())
assert b.inspect_layout(root,policy,installed=True)==b.expected_tree(policy)
assert (root/"wp-content/uploads").stat().st_uid==33
PY
    docker exec --user 33:33 "$wp" sh -ec '
      for p in /var/www/html /var/www/html/wp-content /var/www/html/wp-config.php /var/www/html/wp-content/mu-plugins /var/www/html/wp-content/mu-plugins/000-bakata-c1-first-release.php /var/www/html/wp-content/mu-plugins/bakata-c1-bridge /var/www/html/wp-content/mu-plugins/bakata-c1-bridge/guard.php; do
        test ! -w "$p"
      done
      test -w /var/www/html/wp-content/uploads
    '
    # Real WP media API, with a fresh local attachment in each phase.
    media_id=$(cli media import /fixtures/sample.png --title="C1 fixture $phase" --porcelain)
    [[ "$media_id" =~ ^[1-9][0-9]*$ ]]
    docker exec --user 33:33 -e C1_MEDIA_ID="$media_id" "$wp" php -r '
        require "/var/www/html/wp-load.php";
        $id=(int)getenv("C1_MEDIA_ID");
        $path=get_attached_file($id);
        $url=wp_get_attachment_url($id);
        if (get_post_type($id)!=="attachment" || !is_string($path) ||
            !str_starts_with($path,"/var/www/html/wp-content/uploads/") ||
            !is_file($path) || !is_string($url) || !str_starts_with($url,"http://localhost/")) exit(2);
        $context=stream_context_create(["http"=>["timeout"=>15]]);
        $body=file_get_contents($url,false,$context);
        if (!is_string($body) || hash("sha256",$body)!==hash_file("sha256",$path)) exit(3);
        echo "C1_BRIDGE_MEDIA_IMPORT_AND_HTTP PASS\n";
    '
    # Exact candidate probe, hash helper and observation admission on the
    # native fixture. Do not patch the probe or call the PROD-only collector.
    PYTHONPATH="$repo/scripts" python3 -B - "$wp" "$db" "$network" "$expected" "$phase" "$temp/layout-policy.json" <<'PY'
import json,sys,subprocess,hashlib
from pathlib import Path
import bakata_c1_bridge_evidence as evidence
import bakata_c1_live_collector as live
wp,db,network,origin,phase,policy_path=sys.argv[1:]
assert phase in ("legacy","native","rollback")
assert origin==(evidence.NATIVE if phase=="native" else evidence.COMPANION)
def inspect(name):
    return json.loads(subprocess.check_output(["docker","inspect","--type=container",name]))[0]
w,d=inspect(wp),inspect(db)
for item in (w,d):
    assert item["State"]["Running"] and not item["HostConfig"]["PortBindings"]
    assert set(item["NetworkSettings"]["Networks"])=={network}
assert json.loads(subprocess.check_output(["docker","network","inspect",network]))[0]["Internal"] is True
enrollment=json.loads(Path(policy_path).read_text())
review={"database":"fixture","prefix":"wp_"}
hashes=evidence.file_hashes(w["Id"],origin)
assert hashes==evidence.expected_hashes(enrollment,origin)
assert live.active_actions(d["Id"],review)==0
raw=live.command("exec","--user","33:33",w["Id"],"/usr/bin/timeout","--signal=TERM",
                 "--kill-after=3s","20s","php","-r",evidence.PROBE,timeout=30)
assert len(raw)<=16384
observed=live.parse(raw)
evidence.validate_observation(observed,enrollment,review,origin)
assert live.active_actions(d["Id"],review)==0
assert evidence.file_hashes(w["Id"],origin)==hashes
for name,before in ((wp,w),(db,d)):
    after=inspect(name)
    assert after["Id"]==before["Id"] and after["State"]["StartedAt"]==before["State"]["StartedAt"]
# Negative check against the other phase's origin using the actual observation.
other=evidence.COMPANION if origin==evidence.NATIVE else evidence.NATIVE
try:
    evidence.validate_observation(observed,enrollment,review,other)
except ValueError:
    pass
else:
    raise AssertionError("wrong reflection origin admitted")
print("C1_BRIDGE_EXACT_PROBE_PHASE "+phase+" PASS",flush=True)
print(json.dumps({"source":"90aebcd3e37fe24c442f210568d874756f2af3c7","phase":phase,"probe_sha256":evidence.PROBE_SHA256,
    "origin":observed["origin"],"flags":observed["flags"],"in_progress":0,
    "production_access":False,"full_collect_exercised":False}),flush=True)
PY
    echo "C1_BRIDGE_PHASE $phase PASS"
}
# Swap the tiny fixture plugin while WordPress is stopped. This is not the
# production release executor: it models the old/new PHP entry paths only.
switch_phase() {
    docker stop "$wp" >/dev/null
    docker run --rm --pull=never --network none --entrypoint /bin/sh \
      -v "$wpvol:/var/www/html" -v "$temp:/fixtures:ro" "$wpimage" -ec '
        p=/var/www/html/wp-content/plugins/bakata-core
        if [ "$1" = native ]; then
          mkdir -p "$p/src/Observability"
          cp /fixtures/containment.php "$p/src/Observability/C1SchedulerContainment.php"
          cp /fixtures/native.php "$p/bakata-core.php"
        else
          rm -f "$p/src/Observability/C1SchedulerContainment.php"
          cp /fixtures/legacy.php "$p/bakata-core.php"
        fi
      ' fixture "$1"
    docker start "$wp" >/dev/null
}
check_phase legacy "$companion"
switch_phase native
check_phase native "$native"
switch_phase legacy
check_phase rollback "$companion"
echo 'C1_BRIDGE_EXACT_PROBE_NATIVE PASS; exact probe and admission primitives; synthetic Core; no full collect or production access'
