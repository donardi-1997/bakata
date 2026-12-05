<?php
// Create the homepage cart item and coupon only in the isolated CI store.
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES') !== '1'
    || !in_array(wp_parse_url(home_url(), PHP_URL_HOST), ['localhost', '127.0.0.1'], true)
    || !class_exists('WC_Coupon') || !class_exists('WC_Product_Simple')) {
    throw new RuntimeException('Refusing fixtures outside isolated CI.');
}
if (wc_get_coupon_id_by_code('ci-bakata-cart-5000')) {
    throw new RuntimeException('Fixture coupon already exists.');
}
if (wc_get_product_id_by_sku('ci-bakata-cart-featured')) {
    throw new RuntimeException('Fixture cart product already exists.');
}
$product = new WC_Product_Simple();
$product->set_name('CI Featured Visible');
$product->set_sku('ci-bakata-cart-featured');
$product->set_status('publish');
$product->set_catalog_visibility('visible');
$product->set_featured(true);
$product->set_regular_price('129900');
$product->set_stock_status('instock');
$product->save();
update_option('woocommerce_enable_coupons', 'yes');
$coupon = new WC_Coupon();
$coupon->set_code('ci-bakata-cart-5000');
$coupon->set_discount_type('fixed_cart');
$coupon->set_amount('5000');
$coupon->save();
echo "Disposable cart product and coupon configured.\n";
