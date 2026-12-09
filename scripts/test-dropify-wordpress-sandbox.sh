#!/usr/bin/env bash
# Only the disposable GitHub Actions runner, never the dev host.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]] || { echo 'Isolated hosted CI required'; exit 1; }
[[ ( $# == 2 || $# == 3 ) && -f $1 && -f $2 ]] || { echo 'Pass validated Dropify ZIP and WooCommerce ZIP [normal-offset|commercial|commercial-draft]'; exit 1; }
variant=${3:-catalog-only}
[[ "$variant" == catalog-only || "$variant" == normal-offset || "$variant" == commercial || "$variant" == commercial-draft ]] || exit 1
dropify=$(realpath "$1")
woo=$(realpath "$2")
repo=$(cd "$(dirname "$0")/.." && pwd)
tag="bk-sandbox-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
[[ $tag =~ ^bk-sandbox-[0-9]+-[0-9]+$ ]]
network="$tag-net"
volume="$tag-wp"
db="$tag-db"
wp="$tag-wp"
dbvol="$tag-dbdata"
temp=$(mktemp -d)
chmod 755 "$temp"
cleanup() {
  docker rm -f "$wp" "$db" >/dev/null 2>&1 || true
  docker volume rm "$volume" "$dbvol" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
  rm -rf -- "$temp"
}
# Refuse pre-existing resources; cleanup only unique resources created here.
for n in "$db" "$wp"; do if docker inspect "$n" >/dev/null 2>&1; then exit 1; fi; done
for v in "$volume" "$dbvol"; do if docker volume inspect "$v" >/dev/null 2>&1; then exit 1; fi; done
if docker network inspect "$network" >/dev/null 2>&1; then exit 1; fi
trap cleanup EXIT
cp "$dropify" "$temp/dropify.zip"
cp "$woo" "$temp/woocommerce.zip"
cp "$repo/tools/dropify-quarantine/sandbox-fixture.php" "$temp/sandbox-fixture.php"
cp "$repo/scripts/test-dropify-sandbox-http.php" "$temp/http.php"
cp "$repo/scripts/dropify-capture-page.php" "$temp/capture-page.php"
cp "$repo/scripts/test-dropify-commercial-draft-wordpress.php" "$temp/commercial-draft.php"
chmod 644 "$temp/"*
# Match the pinned runtime already used by compose.yaml. No mutable image tags.
db_image='mariadb@sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5'
wp_image='wordpress@sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5'
cli_image='wordpress@sha256:fc50189ac8d3256891d0d964f8d80cf62189eb6262f53c7fd8bfc40debd71029'
for image in "$db_image" "$wp_image" "$cli_image"; do
  docker pull "$image" >/dev/null
done
docker network create --internal "$network" >/dev/null
test "$(docker network inspect --format '{{.Internal}}' "$network")" = true
docker volume create "$volume" >/dev/null
docker volume create "$dbvol" >/dev/null
docker run -d --pull=never --name "$db" --network "$network" --network-alias db \
  -e MARIADB_DATABASE=fixture -e MARIADB_USER=fixture -e MARIADB_PASSWORD=ci-db-only \
  -e MARIADB_ROOT_PASSWORD=ci-root-only -v "$dbvol:/var/lib/mysql" "$db_image" >/dev/null
common=(-e WORDPRESS_DB_HOST=db:3306 -e WORDPRESS_DB_NAME=fixture -e WORDPRESS_DB_USER=fixture \
  -e WORDPRESS_DB_PASSWORD=ci-db-only -e BAKATA_DROPIFY_SANDBOX=1 \
  -e "WORDPRESS_CONFIG_EXTRA=define('WP_ENVIRONMENT_TYPE','staging');" \
  -v "$volume:/var/www/html" -v "$temp:/fixtures:ro")
docker run -d --pull=never --name "$wp" --network "$network" "${common[@]}" "$wp_image" >/dev/null
for i in $(seq 1 90); do
  if docker exec "$db" healthcheck.sh --connect --innodb_initialized >/dev/null 2>&1 &&
     docker exec "$wp" test -f /var/www/html/wp-config.php &&
     docker exec "$wp" test -f /var/www/html/wp-includes/version.php; then break; fi
  test "$i" -lt 90
  sleep 2
done
cli() {
  docker run --rm --pull=never --network "$network" --user 33:33 -e HOME=/tmp "${common[@]}" \
    "$cli_image" wp "$@"
}
cli core install --url=http://localhost --title='Dropify isolated fixture' --admin_user=sandbox_admin \
  --admin_password=ci-sandbox-only-password-2026 --admin_email=admin@example.invalid --skip-email
# The MU fixture blocks ALL external WP HTTP requests, independent of network isolation.
docker exec "$wp" sh -ec 'mkdir -p /var/www/html/wp-content/mu-plugins; cp /fixtures/sandbox-fixture.php /var/www/html/wp-content/mu-plugins/'
echo 'Install pinned WooCommerce fixture'
cli plugin install /fixtures/woocommerce.zip
test "$(cli core version)" = 7.1.5 || { echo 'Unexpected WordPress version' >&2; exit 1; }
test "$(cli plugin get woocommerce --field=version)" = 11.3.1 || { echo 'Unexpected WooCommerce version' >&2; exit 1; }
cli plugin activate woocommerce
cli plugin is-active woocommerce || { echo 'WooCommerce activation failed' >&2; exit 1; }
cli option update woocommerce_default_country CO
cli option update woocommerce_currency COP
cli user create sandbox_reader reader@example.invalid --role=subscriber --user_pass=ci-sandbox-only-password-2026
echo "Install audited Dropify $variant package"
cli plugin install /fixtures/dropify.zip || { echo 'Dropify package installation failed' >&2; exit 1; }
echo "Activate audited Dropify $variant package"
cli plugin activate wc-dropi-integration || { echo 'Dropify activation failed' >&2; exit 1; }
cli plugin is-active wc-dropi-integration || { echo 'Dropify inactive after activation' >&2; exit 1; }
if [[ "$variant" == normal-offset || "$variant" == commercial || "$variant" == commercial-draft ]]; then
  test "$(cli plugin get wc-dropi-integration --field=version)" = 4.7.3
  # Fixture only: no real token, no provider call, no checkout or order.
  cli eval 'if (get_option("bk_fixture_http_calls",0) || get_option("bk_fixture_unexpected_provider")!==false || get_option("bk_fixture_bad_request")!==false) throw new RuntimeException("Unexpected outbound attempt during boot"); foreach(["wp_ajax_nopriv_import","wp_ajax_nopriv_get-woo-products","wp_ajax_nopriv_send_order_to_dropi"] as $hook) if(has_action($hook)) throw new RuntimeException("Anonymous commercial hook"); if(!class_exists("WooCommerce") || !class_exists("WC_Product_Simple")) throw new RuntimeException("WooCommerce runtime missing"); if(get_option("woocommerce_default_country")!=="CO" || get_option("woocommerce_currency")!=="COP") throw new RuntimeException("Fixture country/currency mismatch");'
  cli eval '$p=new WC_Product_Simple(); $p->set_name("Synthetic Dropify compatibility draft"); $p->set_status("draft"); $p->set_regular_price("10000"); $id=$p->save(); $r=wc_get_product($id); if(!$id||!$r||$r->get_status()!=="draft"||$r->get_regular_price()!=="10000") throw new RuntimeException("Draft CRUD failed"); $r->set_regular_price("11000"); $r->save(); if(wc_get_product($id)->get_regular_price()!=="11000") throw new RuntimeException("Draft update failed"); if(wp_count_posts("product")->publish||wc_orders_count("processing")) throw new RuntimeException("Unexpected commercial mutation"); $r->delete(true); if(wc_get_product($id)) throw new RuntimeException("Fixture delete failed"); if(get_option("bk_fixture_http_calls",0)||get_option("bk_fixture_unexpected_provider")!==false||get_option("bk_fixture_bad_request")!==false) throw new RuntimeException("Unexpected outbound attempt");'
  if [[ "$variant" == commercial-draft ]]; then
    cli eval-file /fixtures/commercial-draft.php
  fi
  echo "$variant candidate: pinned WordPress/WooCommerce activation and synthetic draft CRUD PASS; provider requests zero."
  exit 0
fi
cli eval 'global $wpdb; $table=$wpdb->prefix."dropi_tokens"; if($wpdb->get_var($wpdb->prepare("SHOW TABLES LIKE %s",$wpdb->esc_like($table)))!==null) throw new RuntimeException("Activation migrated token table"); if($wpdb->query("CREATE TABLE `".$table."` (id int NOT NULL PRIMARY KEY, store tinytext NOT NULL, token varchar(1000) NOT NULL, create_prod_empr boolean, sync varchar(50))")===false) throw new RuntimeException("Fixture schema"); if($wpdb->insert($table,["id"=>7,"store"=>"Fixture store","token"=>"ci-only-token-canary","create_prod_empr"=>0,"sync"=>"MANUALMENTE"])!==1) throw new RuntimeException("Fixture token row");'
cli option update bk_fixture_http_calls 0
docker exec "$wp" php /fixtures/http.php disabled
test "$(cli option get bk_fixture_http_calls)" = 0
cli option update bk_fixture_expiry "$(($(date +%s)+600))"
cli option update bk_fixture_enabled 1
docker exec "$wp" php /fixtures/http.php subscriber
test "$(cli option get bk_fixture_http_calls)" = 0
docker exec "$wp" php /fixtures/http.php invalid-nonce
test "$(cli option get bk_fixture_http_calls)" = 0
cli eval '$name="bk_dropify_catalog_".hash("sha256","ci-wordpress-approval"); if(get_option($name)!==false) throw new RuntimeException("Invalid nonce consumed authorization");'
docker exec "$wp" php /fixtures/http.php enabled > "$temp/snapshot.json"
test "$(cli option get bk_fixture_http_calls)" = 1
cli eval 'global $wpdb; foreach(["bk_fixture_unexpected_provider","bk_fixture_bad_request","bk_fixture_unsafe_hook"] as $key) if(get_option($key)!==false) throw new RuntimeException("Unexpected fixture behavior"); $name="bk_dropify_catalog_".hash("sha256","ci-wordpress-approval"); $rows=$wpdb->get_results($wpdb->prepare("SELECT autoload,option_value FROM $wpdb->options WHERE option_name=%s",$name)); if(count($rows)!==1||$rows[0]->autoload!=="no"||str_contains($rows[0]->option_value,"canary")) throw new RuntimeException("Invalid receipt"); if(wp_count_posts("product")->publish || wp_count_posts("product")->draft || wc_orders_count("processing")) throw new RuntimeException("Unexpected commercial mutation");'
PYTHONPATH="$repo/services/intelligence" python3 -m intelligence.dropify_bridge --db "$temp/catalog.sqlite" ingest "$temp/snapshot.json" --operator ci-wordpress
PYTHONPATH="$repo/services/intelligence" python3 -m intelligence.dropify_bridge --db "$temp/catalog.sqlite" candidates --store 7 --in-stock | python3 -c 'import json,sys; r=json.load(sys.stdin); assert len(r)==1 and r[0]["external_id"]=="96" and r[0]["base_price"]=="7000.25"'
echo 'Real WordPress/WooCommerce sandbox: activation, admin HTTP, MariaDB receipt and offline archive passed.'

# Reuse the same disposable WordPress installation and synthetic token.
cli option update bk_fixture_enabled 0
cli option update bk_fixture_http_calls 0
expiry=$(($(date +%s)+600))
cli option update bk_fixture_batch_expiry "$expiry"
cli option update bk_fixture_batch_enabled 1
# Fixed reviewed wrapper: receives only run, store and page arguments.
{
  printf '#!/usr/bin/env bash\nexec '
  printf '%q ' docker run --rm --pull=never --network "$network" --user 33:33 -e HOME=/tmp "${common[@]}" "$cli_image" wp --user=sandbox_admin eval-file /fixtures/capture-page.php
  printf '"$@"\n'
} > "$temp/capture-wrapper"
chmod 700 "$temp/capture-wrapper"
# Unauthorized page or subscriber must not consume a receipt.
if cli --user=sandbox_reader eval-file /fixtures/capture-page.php ci-paged-capture 7 1; then exit 1; fi
if cli --user=sandbox_admin eval-file /fixtures/capture-page.php ci-paged-capture 7 2; then exit 1; fi
test "$(cli option get bk_fixture_http_calls)" = 0
run_capture() {
  PYTHONPATH="$repo/services/intelligence" python3 -m intelligence.dropify_capture --workspace "$temp/batch" \
    --db "$temp/catalog.sqlite" --wrapper "$temp/capture-wrapper" --run ci-paged-capture --store 7 \
    --first 1 --last 3 --until "$expiry" --operator ci-wordpress
}
run_capture | python3 -c 'import json,sys; r=json.load(sys.stdin); assert r["pages_archived"]==2 and r["unique_ids_in_window"]==13 and r["new_observations"]==13 and r["connector_calls_this_execution"]==2 and r["stop_reason"]=="partial-or-empty-page" and not r["coverage_verified"]'
run_capture | python3 -c 'import json,sys; r=json.load(sys.stdin); assert r["pages_archived"]==2 and r["connector_calls_this_execution"]==0 and r["new_observations"]==0'
test "$(cli option get bk_fixture_http_calls)" = 2
# A directly repeated page and a page after a partial response both fail closed.
if cli --user=sandbox_admin eval-file /fixtures/capture-page.php ci-paged-capture 7 1; then exit 1; fi
if cli --user=sandbox_admin eval-file /fixtures/capture-page.php ci-paged-capture 7 3; then exit 1; fi
test "$(cli option get bk_fixture_http_calls)" = 2
cli eval 'global $wpdb; foreach(["bk_fixture_unexpected_provider","bk_fixture_bad_request","bk_fixture_unsafe_hook"] as $key) if(get_option($key)!==false) throw new RuntimeException("Unexpected fixture behavior"); if(wp_count_posts("product")->publish || wp_count_posts("product")->draft || wc_orders_count("processing")) throw new RuntimeException("Unexpected commercial mutation");'
PYTHONPATH="$repo/services/intelligence" python3 -m intelligence.dropify_bridge --db "$temp/catalog.sqlite" candidates --store 7 --in-stock | python3 -c 'import json,sys; r=json.load(sys.stdin); assert len(r)==14 and len({x["external_id"] for x in r})==14 and all("canary" not in json.dumps(x) for x in r)'
echo 'Paged WP-CLI connector to SQLite archive: 13 unique projected fixture products, two calls, replay zero calls.'
