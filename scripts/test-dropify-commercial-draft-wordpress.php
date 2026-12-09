<?php
/** Run only inside the disposable isolated WordPress fixture, never PROD. */
if (getenv('BAKATA_DROPIFY_SANDBOX') !== '1' || wp_get_environment_type() !== 'staging'
    || home_url() !== 'http://localhost' || !defined('WP_CLI') || !WP_CLI) {
    throw new RuntimeException('Disposable sandbox required');
}
$canary = 'ci-only-draft-token-canary';
$GLOBALS['bk_commercial_fixture_calls'] = [];
add_filter('pre_http_request', static function ($pre, $args, $url) use ($canary) {
    $GLOBALS['bk_commercial_fixture_calls'][] = [$url, $args['method'] ?? ''];
    if ($url !== 'https://api.dropi.co/integrations/products/v2/42'
        || ($args['method'] ?? '') !== 'GET'
        || ($args['headers']['dropi-integration-key'] ?? '') !== $canary
        || ($args['sslverify'] ?? null) !== true || ($args['redirection'] ?? null) !== 0) {
        return new WP_Error('fixture_denied', 'Unexpected request denied');
    }
    return ['headers' => [], 'response' => ['code' => 200, 'message' => 'OK'],
        'body' => wp_json_encode(['isSuccess' => true, 'objects' => [
            'id' => 42, 'name' => 'Synthetic dropify draft', 'description' => 'Fixture only',
            'suggested_price' => 10000, 'sku' => 'fixture-draft-42', 'stock' => 5,
            'photos' => [['id' => 1, 'url' => '/fixture.png', 'urlS3' => 'fixture.png']],
            'categories' => [['name' => 'Synthetic category']],
        ]]), 'cookies' => [], 'filename' => null];
}, PHP_INT_MAX, 3);
$model = JPIODFW_ProductsModel::GetInstance();
$store = [(object) ['id' => 7, 'store' => 'Fixture store', 'token' => $canary]];
$existing = new WC_Product_Simple();
$existing->set_name('Existing product must not change');
$existing->set_status('draft');
$existing_id = $existing->save();
$before = get_post($existing_id, ARRAY_A);
$blocked = $model->import_product(42, null, null, null, null, null, null, null,
    null, 'SYNC', $existing_id, null, null, null, null, $store);
if (($blocked['success'] ?? true) !== false || get_post($existing_id, ARRAY_A) !== $before
    || count($GLOBALS['bk_commercial_fixture_calls']) !== 0) {
    throw new RuntimeException('Existing product sync was not rejected before network');
}
$blocked_variation = $model->import_product(42, null, null, null, null, null, null, null,
    [1], null, null, [], [1 => $existing_id], null, null, $store);
if (($blocked_variation['success'] ?? true) !== false || count($GLOBALS['bk_commercial_fixture_calls']) !== 0) {
    throw new RuntimeException('Existing variation selection was not rejected');
}
$result = $model->import_product(42, null, null, null, null, null, null, null,
    null, null, null, null, null, null, null, $store);
$ids = get_posts(['post_type' => 'product', 'post_status' => 'draft', 'fields' => 'ids',
    'numberposts' => -1, 'meta_key' => '_dropi_product_id', 'meta_value' => 42]);
if (($result['success'] ?? false) !== true || count($ids) !== 1
    || get_post_status($ids[0]) !== 'draft'
    || count($GLOBALS['bk_commercial_fixture_calls']) !== 1
    || str_contains(wp_json_encode(get_post_meta($ids[0])), $canary)
    || get_post_meta($ids[0], '_dropi_token', true) !== ''
    || get_post_meta($ids[0], '_dropi_product', true) !== ''
    || get_post_thumbnail_id($ids[0])) {
    throw new RuntimeException('Draft import safety invariant failed');
}
if (wp_count_posts('product')->publish || wc_orders_count('processing')) {
    throw new RuntimeException('Unexpected commercial mutation');
}
wp_delete_post($ids[0], true);
wp_delete_post($existing_id, true);
echo "Commercial draft synthetic import, SYNC denial, credential and egress containment PASS\n";
