<?php
declare(strict_types=1);
// Disposable localhost fixture only. This is not a QA or production seeder.
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES') !== '1'
    || getenv('BAKATA_CI_EXTENDED_CATALOG') !== '1'
    || home_url() !== 'http://localhost:8080' || site_url() !== 'http://localhost:8080'
    || !function_exists('wc_get_products') || get_woocommerce_currency() !== 'COP') {
    throw new RuntimeException('Disposable localhost WooCommerce fixture only');
}
if (wc_get_products(['limit'=>1,'return'=>'ids','status'=>['publish','draft','private','pending']])
    || wc_get_orders(['limit'=>1,'return'=>'ids','status'=>array_merge(array_keys(wc_get_order_statuses()),['checkout-draft'])])) {
    throw new RuntimeException('Baseline fixture requires empty products and orders');
}
$source = json_decode(file_get_contents('/bakata-ci/infra/bqi-lightsail/catalog/extended.json'), true, 512, JSON_THROW_ON_ERROR);
$ids = [];
foreach ($source['products'] as $p) {
    if (!$p['baseline']) { continue; }
    $product = new WC_Product_Simple();
    $product->set_sku($p['sku']);
    $product->set_name($p['name']);
    $product->set_description($p['description']);
    $product->set_status('publish');
    $product->set_regular_price((string)$p['regular_price_cop']);
    $product->set_manage_stock(true);
    $product->set_stock_quantity($p['stock']);
    $product->set_stock_status('instock');
    $product->update_meta_data('_bqi_ci_baseline_fixture', $p['sku']);
    $ids[$p['sku']] = (int)$product->save();
}
if (count($ids) !== 3 || count(array_unique($ids)) !== 3 || in_array(0, $ids, true)) {
    throw new RuntimeException('Baseline fixture creation failed');
}
update_option('_bqi_ci_baseline_ids', $ids, false);
ksort($ids);
echo 'BQI_BASELINE_RECEIPT '.json_encode($ids, JSON_THROW_ON_ERROR).PHP_EOL;
