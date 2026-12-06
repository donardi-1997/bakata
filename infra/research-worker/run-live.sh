#!/bin/sh
# Entry point only; never use as proof of network isolation.
set -eu
umask 077
test "$(id -u)" = 33
test "${BAKATA_RESEARCH_LIVE_PILOT:-}" = 1
test "${BAKATA_RESEARCH_FIXTURE+x}" != x
test "${BAKATA_DROPIFY_SANDBOX+x}" != x
wpcli() { wp --path=/opt/bakata/wp --skip-packages "$@"; }
test "$#" -ge 1
mode="$1"; shift
unset BAKATA_LIVE_PAGE_MODE
case "$mode" in
  bootstrap)
    test "$#" = 0
    # No bootstrap on an existing DB; do not recreate failed or partial state.
    php -r '$p=file_get_contents("/run/bakata-private/db-password"); if(!is_string($p)||!preg_match("/\\A[0-9a-f]{64}\\z/D",$p)) exit(1); $db=new mysqli("127.0.0.1","research",$p,"research",3306); if($db->query("SHOW TABLES")->num_rows!==0) exit(1);'
    admin=$(php -r 'echo bin2hex(random_bytes(32));')
    wpcli core install --url=https://research.invalid --title='Bakata research reader' --admin_user=research_admin --admin_email=admin@example.invalid --admin_password="$admin" --skip-email >&2
    unset admin
    wpcli plugin activate woocommerce wc-dropi-integration >&2
    wpcli option update woocommerce_default_country CO >&2
    wpcli option update woocommerce_currency COP >&2
    wpcli eval 'global $wpdb; $table=$wpdb->prefix."dropi_tokens"; if($wpdb->get_var($wpdb->prepare("SHOW TABLES LIKE %s",$wpdb->esc_like($table)))!==null) throw new RuntimeException("Unexpected token table"); if($wpdb->query("CREATE TABLE `".$table."` (id int NOT NULL PRIMARY KEY, store tinytext NOT NULL, token varchar(1000) NOT NULL, create_prod_empr boolean, sync varchar(50))")===false) throw new RuntimeException("Research schema failed");' >&2
    ;;
  doctor)
    test "$#" = 0
    test "$(wpcli core version)" = 7.1.5
    test "$(wpcli plugin get woocommerce --field=version)" = 11.3.1
    test "$(wpcli plugin get wc-dropi-integration --field=version)" = 4.7.3
    wpcli plugin is-active woocommerce
    wpcli plugin is-active wc-dropi-integration
    wpcli --user=research_admin eval 'global $wpdb; $g=$GLOBALS["bakata_live_catalog_http_gate"]??null; if(!$g instanceof BakataLiveCatalogHttpGate || $g->admitted()!==0 || home_url()!=="https://research.invalid" || wp_get_environment_type()!=="staging" || defined("BAKATA_DROPIFY_BATCH_ENABLED") || !class_exists("SQLite3") || !current_user_can("manage_options") || !is_wp_error(wp_remote_post("https://api.dropi.co/integrations/products/index",["timeout"=>1]))) throw new RuntimeException("Unexpected live candidate identity or HTTP gate"); foreach(["wp_ajax_import","wp_ajax_nopriv_import","wp_ajax_get-woo-products","wp_ajax_nopriv_send_order_to_dropi"] as $hook) if(has_action($hook)) throw new RuntimeException("Commercial hook enabled"); if(wp_count_posts("product")->publish || wp_count_posts("product")->draft || wc_orders_count("processing")) throw new RuntimeException("Unexpected commercial state"); if((int)$wpdb->get_var("SELECT COUNT(*) FROM ".$wpdb->prefix."dropi_tokens")!==0) throw new RuntimeException("Doctor requires unprovisioned credential"); echo "LIVE_CANDIDATE_BOOT_PASS";'
    ;;
  page)
    test "$#" = 4
    test "${BAKATA_PILOT_RUN:-}" = "$1"
    test "${BAKATA_PILOT_STORE:-}" = "$2"
    test -f /run/bakata-pilot/ledger.sqlite
    test ! -L /run/bakata-pilot/ledger.sqlite
    export BAKATA_LIVE_PAGE_MODE=1
    exec wp --path=/opt/bakata/wp --skip-packages --user=research_admin eval-file /opt/bakata/live-catalog-entry.php "$@"
    ;;
  *) exit 1 ;;
esac
