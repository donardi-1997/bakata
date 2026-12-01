<?php
/**
 * Verify the local demo store through WordPress and WooCommerce APIs.
 * Run with: wp eval-file /opt/bakata/scripts/verify-demo-store.php
 */

if (! defined('WP_CLI') || ! WP_CLI) {
    exit("This script must run through WP-CLI.\n");
}

if (! class_exists('WooCommerce')) {
    WP_CLI::error('WooCommerce is not active.');
}

$skus = [
    'BAK-DEMO-001',
    'BAK-DEMO-002',
    'BAK-DEMO-003',
    'BAK-DEMO-004',
    'BAK-DEMO-005',
];

$missing_skus = array_values(array_filter($skus, static function (string $sku): bool {
    return ! wc_get_product_id_by_sku($sku);
}));

if ($missing_skus) {
    WP_CLI::error('Missing demo products: ' . implode(', ', $missing_skus));
}

$orders = wc_get_orders([
    'limit' => 1,
    'return' => 'objects',
    'meta_key' => '_bakata_demo_order',
    'meta_value' => '1',
]);

if (! $orders) {
    WP_CLI::error('No demo order found.');
}

$order = $orders[0];
$currency = get_option('woocommerce_currency');
$country = get_option('woocommerce_default_country');

WP_CLI::log('WordPress: installed');
WP_CLI::log('WooCommerce: active');
WP_CLI::log(sprintf('Demo products: %d/%d', count($skus), count($skus)));
WP_CLI::log(sprintf('Demo order: #%d (%s)', $order->get_id(), $order->get_status()));
WP_CLI::log(sprintf('Store settings: %s / %s', $currency, $country));
WP_CLI::success('Local demo store verification passed.');
