<?php
// Run only with WP-CLI in a disposable installation containing product fixtures.
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES') !== '1'
    || !in_array(wp_parse_url(home_url(), PHP_URL_HOST), ['localhost', '127.0.0.1'], true)) {
    throw new RuntimeException('Disposable local fixtures required.');
}
$ids = wc_get_products(['slug' => 'ci-pdp-simple', 'return' => 'ids', 'limit' => 1]);
if (count($ids) !== 1 || !($product = wc_get_product($ids[0]))) {
    throw new RuntimeException('Missing simple fixture.');
}
$callbacks = [];
foreach (($GLOBALS['wp_filter']['woocommerce_add_to_cart_redirect']->callbacks[10] ?? []) as $entry) {
    if ($entry['function'] instanceof Closure) {
        $reflection = new ReflectionFunction($entry['function']);
        $file = basename($reflection->getFileName());
        if (in_array($file, ['store-catalog.php', 'store-product.php'], true)) {
            $callbacks[] = $file;
        }
    }
}
if ($callbacks !== ['store-catalog.php', 'store-product.php']) {
    throw new RuntimeException('Unexpected priority/order: ' . wp_json_encode($callbacks));
}
$prior = home_url('/ci-existing-redirect/');
$cart = wc_get_cart_url();
$detail = get_permalink($product->get_id());
$checkout = wc_get_checkout_url();
$buy = ['bakata_product_redirect' => '1', 'bakata_buy_now' => '1'];
$tests = [
    ['normal', 'POST', ['bakata_product_redirect' => '1'], false, $detail],
    ['missing', 'POST', [], false, false],
    ['empty', 'POST', ['bakata_product_redirect' => ''], false, false],
    ['zero', 'POST', ['bakata_product_redirect' => '0'], false, false],
    ['array', 'POST', ['bakata_product_redirect' => ['1']], false, false],
    ['get', 'GET', ['bakata_product_redirect' => '1'], false, false],
    ['existing-url', 'POST', ['bakata_product_redirect' => '1'], $prior, $prior],
    ['catalog', 'POST', ['bakata_cart_redirect' => '1'], false, $cart],
    ['both', 'POST', ['bakata_cart_redirect' => '1', 'bakata_product_redirect' => '1'], false, $cart],
    ['both-existing-url', 'POST', ['bakata_cart_redirect' => '1', 'bakata_product_redirect' => '1'], $prior, $cart],
    ['buy', 'POST', $buy, false, $checkout],
    ['buy-without-marker', 'POST', ['bakata_buy_now' => '1'], false, false],
    ['buy-get', 'GET', $buy, false, false],
    ['buy-zero', 'POST', ['bakata_product_redirect' => '1', 'bakata_buy_now' => '0'], false, $detail],
    ['buy-array', 'POST', ['bakata_product_redirect' => '1', 'bakata_buy_now' => ['1']], false, $detail],
    ['buy-existing-url', 'POST', $buy, $prior, $prior],
    ['bad-catalog-product', 'POST', ['bakata_cart_redirect' => ['1'], 'bakata_product_redirect' => '1'], false, $detail],
];
$optionNo = static fn() => 'no';
add_filter('pre_option_woocommerce_cart_redirect_after_add', $optionNo);
foreach ($tests as [$name, $method, $post, $initial, $expected]) {
    $_SERVER['REQUEST_METHOD'] = $method;
    $_POST = $post;
    $actual = apply_filters('woocommerce_add_to_cart_redirect', $initial, $product);
    if ($actual !== $expected) {
        throw new RuntimeException($name . ': ' . wp_json_encode([$actual, $expected]));
    }
    echo "PASS $name\n";
}
$_SERVER['REQUEST_METHOD'] = 'POST';
$_POST = ['bakata_product_redirect' => '1'];
if (apply_filters('woocommerce_add_to_cart_redirect', false, null) !== false
    || apply_filters('woocommerce_add_to_cart_redirect', false, new WC_Product_Grouped()) !== false) {
    throw new RuntimeException('Invalid or unsupported product changed redirect.');
}
$_POST = $buy;
if (apply_filters('woocommerce_add_to_cart_redirect', false, new WC_Product_Grouped()) !== false
    || apply_filters('woocommerce_add_to_cart_redirect', false, new WC_Product_External()) !== false) {
    throw new RuntimeException('Invalid or unsupported product changed redirect.');
}
$earlier = static fn() => $prior;
add_filter('woocommerce_add_to_cart_redirect', $earlier, 5);
if (apply_filters('woocommerce_add_to_cart_redirect', false, $product) !== $prior) {
    throw new RuntimeException('Earlier redirect was overwritten by product filter.');
}
remove_filter('woocommerce_add_to_cart_redirect', $earlier, 5);
echo "PASS unsupported-product\nPASS earlier-filter\n";
remove_filter('pre_option_woocommerce_cart_redirect_after_add', $optionNo);
add_filter('pre_option_woocommerce_cart_redirect_after_add', static fn() => 'yes');
$_SERVER['REQUEST_METHOD'] = 'POST';
$_POST = ['bakata_product_redirect' => '1'];
if (apply_filters('woocommerce_add_to_cart_redirect', false, $product) !== $cart) {
    throw new RuntimeException('Configured cart redirect not respected.');
}
$_POST = $buy;
if (apply_filters('woocommerce_add_to_cart_redirect', false, $product) !== $checkout) {
    throw new RuntimeException('Buy now must go to checkout with the cart option on.');
}
echo "PASS buy-cart-option\n";
$_POST = ['bakata_product_redirect' => '1'];
add_filter('woocommerce_add_to_cart_redirect', static fn() => $prior, 20);
if (apply_filters('woocommerce_add_to_cart_redirect', false, $product) !== $prior) {
    throw new RuntimeException('Later filter cannot override.');
}
echo "PASS cart-option\nPASS later-filter\n";
// The buy panel belongs to the page's own product: grouped rows fire the same quantity hook per child.
$GLOBALS['wp_query'] = new WP_Query(['p' => $product->get_id(), 'post_type' => 'product']);
$panel = static function (WC_Product $current): string {
    $GLOBALS['product'] = $current;
    ob_start();
    do_action('woocommerce_after_add_to_cart_quantity');
    return ob_get_clean();
};
if (!str_contains($panel($product), 'name="bakata_buy_now"')) {
    throw new RuntimeException('Missing Comprar for the page product.');
}
$other = new WC_Product_Simple(); // any product that is not the page's own
if ($panel($other) !== '') {
    throw new RuntimeException('Another product printed buy controls: ' . $panel($other));
}
echo "PASS buy-panel-scope\n";
