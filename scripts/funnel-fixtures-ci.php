<?php
// Disposable local-only storefront fixtures for the full-funnel sale rehearsal.
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES') !== '1'
    || !in_array(wp_parse_url(home_url(), PHP_URL_HOST), ['localhost', '127.0.0.1'], true)
    || !class_exists('WC_Shipping_Zone') || !function_exists('wc_get_products')) {
    throw new RuntimeException('Refusing funnel fixtures outside isolated CI.');
}
update_option('woocommerce_default_country', 'CO');
update_option('woocommerce_allowed_countries', 'specific');
update_option('woocommerce_specific_allowed_countries', ['CO']);
update_option('woocommerce_ship_to_countries', 'specific');
update_option('woocommerce_specific_ship_to_countries', ['CO']);
update_option('woocommerce_enable_guest_checkout', 'yes');
update_option('woocommerce_coming_soon', 'no');
update_option('woocommerce_calc_taxes', 'no');

$zone = null;
foreach (WC_Shipping_Zones::get_zones() as $row) {
    $candidate = new WC_Shipping_Zone((int) $row['zone_id']);
    $countries = array_column((array) $candidate->get_zone_locations(), 'code');
    if (in_array('CO', $countries, true)) { $zone = $candidate; break; }
}
if ($zone === null) {
    $zone = new WC_Shipping_Zone();
    $zone->set_zone_name('CI Funnel Colombia');
    $zone->set_zone_order(0);
    $zone->add_location('CO', 'country');
    $zone->save();
}
$flat = null;
foreach ($zone->get_shipping_methods() as $method) {
    if ($method->id === 'flat_rate') { $flat = $method; break; }
}
if ($flat === null) {
    $instance = $zone->add_shipping_method('flat_rate');
    if (!$instance) { throw new RuntimeException('Missing funnel shipping method'); }
    $flatId = $instance;
} else {
    $flatId = $flat->instance_id;
}
update_option('woocommerce_flat_rate_' . $flatId . '_settings', [
    'title' => 'CI Funnel Delivery', 'tax_status' => 'none', 'cost' => '12000',
]);
$settings = get_option('woocommerce_bacs_settings', []);
$settings['enabled'] = 'yes';
$settings['title'] = 'CI Funnel Offline payment';
$settings['description'] = 'Disposable local payment simulation; no money is processed.';
update_option('woocommerce_bacs_settings', $settings);

$existing = wc_get_products(['name' => 'CI Funnel Product', 'limit' => 1, 'status' => 'publish', 'return' => 'objects']);
if ($existing) {
    $product = $existing[0];
    $product->set_status('publish');
    $product->set_regular_price('45900');
    $product->set_manage_stock(true);
    $product->set_stock_quantity(5);
    $product->set_stock_status('instock');
    $product->save();
} else {
    $product = new WC_Product_Simple();
    $product->set_name('CI Funnel Product');
    $product->set_slug('ci-funnel-product');
    $product->set_status('publish');
    $product->set_regular_price('45900');
    $product->set_manage_stock(true);
    $product->set_stock_quantity(5);
    $product->set_stock_status('instock');
    $product->set_reviews_allowed(false);
    $product->save();
}

// Capture notifications in the disposable volume instead of sending them.
$mu = WPMU_PLUGIN_DIR . '/bakata-ci-mail-capture.php';
if (!is_dir(WPMU_PLUGIN_DIR)) { mkdir(WPMU_PLUGIN_DIR, 0755, true); }
file_put_contents($mu, <<<'PHP'
<?php
add_filter('pre_wp_mail', static function ($return, $atts) {
    $record = ['to' => $atts['to'] ?? '', 'subject' => $atts['subject'] ?? '',
        'has_body' => trim((string) ($atts['message'] ?? '')) !== ''];
    file_put_contents(WP_CONTENT_DIR . '/uploads/bakata-ci-mail.jsonl', json_encode($record) . "\n", FILE_APPEND | LOCK_EX);
    return true;
}, 10, 2);
PHP
);
$log = wp_upload_dir()['basedir'] . '/bakata-ci-mail.jsonl';
if (file_exists($log)) { unlink($log); }
echo json_encode(['product_id' => $product->get_id(), 'stock' => $product->get_stock_quantity(),
    'price' => $product->get_price(), 'mail_log' => $log], JSON_THROW_ON_ERROR) . "\n";
