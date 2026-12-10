#!/usr/bin/env bash
# Provision the isolated Mercado Pago Checkout Pro sandbox.
# Runs inside the disposable WP-CLI container. Never contacts Mercado Pago.
set -euo pipefail
cd /var/www/html

: "${WP_URL:?}"
: "${WP_TITLE:?}"
: "${WP_ADMIN_USER:?}"
: "${WP_ADMIN_EMAIL:?}"
: "${WP_ADMIN_PASSWORD:?}"

if ! wp core is-installed >/dev/null 2>&1; then
  wp core install \
    --url="$WP_URL" \
    --title="$WP_TITLE" \
    --admin_user="$WP_ADMIN_USER" \
    --admin_password="$WP_ADMIN_PASSWORD" \
    --admin_email="$WP_ADMIN_EMAIL" \
    --skip-email
fi

wp option update timezone_string America/Bogota >/dev/null
wp rewrite structure '/%postname%/' >/dev/null
wp rewrite flush >/dev/null

if ! wp plugin is-installed woocommerce >/dev/null 2>&1; then
  unzip -q /fixtures/woocommerce.zip -d wp-content/plugins
fi
wp plugin activate woocommerce >/dev/null
test "$(wp plugin get woocommerce --field=version)" = "11.3.1"

wp option update woocommerce_currency COP >/dev/null
wp option update woocommerce_default_country CO >/dev/null
wp option update woocommerce_store_address 'Calle sintetica 100' >/dev/null
wp option update woocommerce_store_city 'Bogota' >/dev/null
wp option update woocommerce_store_postcode '110111' >/dev/null
wp option update woocommerce_calc_taxes no >/dev/null
wp option update woocommerce_prices_include_tax no >/dev/null
wp option update woocommerce_enable_guest_checkout yes >/dev/null
wp option update woocommerce_enable_checkout_login_reminder no >/dev/null
wp option update woocommerce_ship_to_countries disabled >/dev/null
wp option update woocommerce_coming_soon no >/dev/null

# HPOS is the order authority for this sandbox.
wp option update woocommerce_custom_orders_table_enabled yes >/dev/null
wp option update woocommerce_custom_orders_table_data_sync_enabled no >/dev/null
wp wc update >/dev/null 2>&1 || true

if ! wp plugin is-installed woocommerce-mercadopago >/dev/null 2>&1; then
  unzip -q /fixtures/mercadopago.zip -d wp-content/plugins
fi
wp plugin activate woocommerce-mercadopago >/dev/null
test "$(wp plugin get woocommerce-mercadopago --field=version)" = "8.11.0"
wp plugin activate bakata-core >/dev/null

# Fail-closed MP options: test mode, no debug logging, no background sync.
wp option update checkbox_checkout_test_mode yes >/dev/null
wp option update _mp_debug_mode no >/dev/null
wp option update _mp_cron_sync_mode no >/dev/null

# Only Checkout Pro is available; every other gateway is disabled.
wp eval '
$gateway = "woo-mercado-pago-basic";
$settings = get_option("woocommerce_" . $gateway . "_settings", array());
if (!is_array($settings)) { $settings = array(); }
$settings["enabled"] = "yes";
update_option("woocommerce_" . $gateway . "_settings", $settings);
foreach (WC()->payment_gateways()->payment_gateways() as $id => $instance) {
    if ($id === $gateway) { continue; }
    $other = get_option("woocommerce_" . $id . "_settings", array());
    if (is_array($other) && (($other["enabled"] ?? "no") === "yes")) {
        $other["enabled"] = "no";
        update_option("woocommerce_" . $id . "_settings", $other);
    }
}
' >/dev/null

# Synthetic catalog only. Virtual products avoid shipping during sandbox checkout.
wp eval '
$catalog = array(
    array("QA-SYN-001", "[QA] Organizador sintetico", 59900, 10),
    array("QA-SYN-002", "[QA] Lampara sintetica", 89900, 10),
    array("QA-SYN-003", "[QA] Botella sintetica", 29900, 10),
);
foreach ($catalog as $row) {
    [$sku, $name, $price, $stock] = $row;
    if (wc_get_product_id_by_sku($sku)) { continue; }
    $product = new WC_Product_Simple();
    $product->set_name($name);
    $product->set_sku($sku);
    $product->set_status("publish");
    $product->set_catalog_visibility("visible");
    $product->set_virtual(true);
    $product->set_manage_stock(true);
    $product->set_stock_quantity($stock);
    $product->set_stock_status("instock");
    $product->set_regular_price((string) $price);
    $product->set_price((string) $price);
    $product->save();
}
' >/dev/null

# Ensure WooCommerce created cart/checkout pages, then add a classic checkout.
wp eval '
if (class_exists("WC_Install") && (int) get_option("woocommerce_checkout_page_id", 0) === 0) {
    WC_Install::create_pages();
}
$classic = get_page_by_path("checkout-clasico");
if (!$classic) {
    wp_insert_post(array(
        "post_title" => "Checkout clasico (sandbox)",
        "post_name" => "checkout-clasico",
        "post_status" => "publish",
        "post_type" => "page",
        "post_content" => "[woocommerce_checkout]",
    ));
}
' >/dev/null
wp rewrite flush >/dev/null

echo "=============================================================="
echo "Mercado Pago Checkout Pro sandbox listo (solo localhost)"
echo "URL WooCommerce : $WP_URL"
echo "Admin           : $WP_URL/wp-admin/ (usuario: $WP_ADMIN_USER)"
echo "Tienda          : $WP_URL/shop/"
echo "Checkout        : $WP_URL/checkout/"
echo "Checkout clasico: $WP_URL/checkout-clasico/"
echo "La contrasena admin local esta en el .env del sandbox; no se imprime."
echo "=============================================================="
wp plugin list --status=active --fields=name,version,status
wp eval 'echo "HPOS activo: " . (class_exists("\\Automattic\\WooCommerce\\Utilities\\OrderUtil") && \Automattic\WooCommerce\Utilities\OrderUtil::custom_orders_table_usage_is_enabled() ? "si" : "no") . PHP_EOL;'
