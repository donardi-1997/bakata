#!/usr/bin/env bash
# Disposable GitHub hosted runner only; never activate a production plugin.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
[[ $# == 2 && -d "$1" && -f "$2" ]]
repo=$(realpath "$1")
woo=$(realpath "$2")
tag="c1-as-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
[[ $tag =~ ^c1-as-[0-9]+-[0-9]+$ ]]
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
cat >"$temp/guard.php" <<'PHP'
<?php
// Fixture only. Real WordPress hooks, no provider traffic.
add_filter('pre_http_request', static fn() => new WP_Error('fixture-no-http','Fixture HTTP disabled'), PHP_INT_MAX);
require '/fixtures/containment.php';
if (getenv('C1_FIXTURE_CONTAINMENT') === '1' || is_file('/fixtures/enable-containment')) {
    define('BAKATA_C1_DISABLE_ASYNC_RUNNER',true);
}
\Bakata\Core\Observability\C1SchedulerContainment::register();
PHP
cat >"$temp/probe.php" <<'PHP'
<?php
if (!class_exists('WooCommerce') || !class_exists('ActionScheduler_AsyncRequest_QueueRunner')
    || !did_action('action_scheduler_init')) throw new RuntimeException('native AS unavailable');
if (!defined('DISABLE_WP_CRON') || DISABLE_WP_CRON !== true) throw new RuntimeException('cron not disabled');
// The native AS allow gate depends on the actual due queue. Seed one synthetic
// no-op action; do not run the queue, dispatch async HTTP or touch real orders.
$id = as_schedule_single_action(time()-60,'bakata_c1_fixture_noop',[], 'c1-proof',true);
if (!$id) {
    $id = as_next_scheduled_action('bakata_c1_fixture_noop',[], 'c1-proof');
    if (!$id) throw new RuntimeException('fixture action missing');
}
if (!ActionScheduler::store()->has_pending_actions_due()) throw new RuntimeException('no due actions');
$runner = new ActionScheduler_AsyncRequest_QueueRunner(ActionScheduler::store());
$allow = new ReflectionMethod($runner, 'allow');
$allow->setAccessible(true);
$expected = getenv('C1_FIXTURE_CONTAINMENT') !== '1';
if ($allow->invoke($runner) !== $expected) throw new RuntimeException('native async gate mismatch');
if (apply_filters('action_scheduler_allow_async_request_runner',true) !== $expected)
    throw new RuntimeException('effective filter mismatch');
if (wc_orders_count('processing') !== 0 || wp_count_posts('product')->publish !== 0)
    throw new RuntimeException('unexpected commercial mutation');
if (!$expected) {
    $evidence = \Bakata\Core\Observability\C1SchedulerContainment::evidence();
    if (count($evidence) !== 6 || in_array(false, $evidence, true))
        throw new RuntimeException('effective containment evidence mismatch');
}
echo 'C1_NATIVE_AS_GATE '.($expected?'DEFAULT_ALLOW':'CONTAINMENT_DENY')." PASS\n";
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
docker exec "$wp" sh -ec 'mkdir -p /var/www/html/wp-content/mu-plugins; cp /fixtures/guard.php /var/www/html/wp-content/mu-plugins/c1-fixture.php'
cli plugin install /fixtures/woocommerce.zip
test "$(cli core version)" = 7.1.5
test "$(cli plugin get woocommerce --field=version)" = 11.3.1
C1_FIXTURE_CONTAINMENT=1 cli plugin activate woocommerce
cli plugin is-active woocommerce
C1_FIXTURE_CONTAINMENT=0 cli eval-file /fixtures/probe.php
C1_FIXTURE_CONTAINMENT=1 cli eval-file /fixtures/probe.php
# Native route probes with the opt-in guard, confined to this synthetic WP.
touch "$temp/enable-containment"
chmod 644 "$temp/enable-containment"
# A direct wp-cron.php invocation must terminate in the guard, not run jobs.
cron_rc=0
cron_output=$(docker exec --user 33:33 "$wp" php /var/www/html/wp-cron.php 2>&1) || cron_rc=$?
test "$cron_rc" -eq 0 || test "$cron_rc" -eq 1
case "$cron_output" in
  *"Scheduler temporarily unavailable."*) ;;
  *) echo 'C1 direct cron guard did not execute' >&2; exit 2 ;;
esac
# Real HTTP dispatch to the native anonymous AJAX route (loopback only).
docker exec --user 33:33 "$wp" php -r '
$context=stream_context_create(["http"=>["method"=>"POST","header"=>"Content-Type: application/x-www-form-urlencoded\r\nHost: localhost\r\n","content"=>"action=as_async_request_queue_runner","ignore_errors"=>true,"timeout"=>15]]);
$body=file_get_contents("http://127.0.0.1/wp-admin/admin-ajax.php",false,$context);
if (!isset($http_response_header[0]) || !preg_match("/^HTTP\/\d(?:\.\d)? 503(?: |$)/",$http_response_header[0]) || !is_string($body) || !str_contains($body,"Scheduler temporarily unavailable.")) exit(2);
echo "C1_NATIVE_AS_AJAX_DENIED PASS\n";'
C1_FIXTURE_CONTAINMENT=1 cli eval-file /fixtures/probe.php
echo 'C1_NATIVE_AS_GATE PASS; no queue execution requested; no provider data'
