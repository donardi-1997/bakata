<?php
// Only disposable local CI, after the homepage and shop suites.
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES') !== '1'
    || !in_array(wp_parse_url(home_url(), PHP_URL_HOST), ['localhost', '127.0.0.1'], true)
    || !function_exists('wc_get_products')) {
    throw new RuntimeException('Refusing fixtures outside isolated CI.');
}
require_once ABSPATH . 'wp-admin/includes/image.php';
$source = get_theme_file_path('assets/images/hero-editorial.webp');
$bytes = file_get_contents($source);
if (!$bytes) { throw new RuntimeException('Missing local CI gallery source.'); }
$images = [];
foreach (['CI gallery front', 'CI gallery detail'] as $title) {
    $upload = wp_upload_bits(sanitize_title($title) . '.webp', null, $bytes);
    if ($upload['error']) { throw new RuntimeException($upload['error']); }
    $id = wp_insert_attachment(['post_title'=>$title, 'post_mime_type'=>'image/webp', 'post_status'=>'inherit'], $upload['file'], 0, true);
    if (is_wp_error($id) || !$id) { throw new RuntimeException('Attachment creation failed.'); }
    wp_update_attachment_metadata($id, wp_generate_attachment_metadata($id, $upload['file']));
    update_post_meta($id, '_wp_attachment_image_alt', $title);
    $images[] = $id;
}
$term = wp_insert_term('CI QA Product Detail', 'product_cat', ['slug'=>'ci-qa-product-detail']);
if (is_wp_error($term)) { throw new RuntimeException($term->get_error_message()); }
$category = (int) $term['term_id'];
$simple = new WC_Product_Simple();
$simple->set_name('CI PDP Simple');
$simple->set_slug('ci-pdp-simple');
$simple->set_status('publish');
$simple->set_regular_price('85000');
$simple->set_sale_price('75000');
$simple->set_manage_stock(true);
$simple->set_stock_quantity(5);
$simple->set_description('CI long description only.');
$simple->set_short_description('CI short description only.');
$simple->set_image_id($images[0]);
$simple->set_gallery_image_ids([$images[1]]);
$simple->set_category_ids([$category]);
$simple->set_reviews_allowed(false);
$simple->save();
$variable = new WC_Product_Variable();
$variable->set_name('CI PDP Variable');
$variable->set_slug('ci-pdp-variable');
$variable->set_status('publish');
$variable->set_description('CI variable description only.');
$variable->set_image_id($images[0]);
$variable->set_gallery_image_ids([$images[1]]);
$variable->set_category_ids([$category]);
$variable->set_reviews_allowed(false);
$attribute = new WC_Product_Attribute();
$attribute->set_id(0);
$attribute->set_name('Color');
$attribute->set_options(['Verde', 'Arena']);
$attribute->set_visible(true);
$attribute->set_variation(true);
$variable->set_attributes([$attribute]);
$variable->save();
foreach ([['Verde', '95000', 5], ['Arena', '105000', 0]] as [$color, $price, $qty]) {
    $variation = new WC_Product_Variation();
    $variation->set_parent_id($variable->get_id());
    $variation->set_status('publish');
    $variation->set_attributes(['color'=>$color]);
    $variation->set_regular_price($price);
    if ($color === 'Verde') { $variation->set_image_id($images[1]); }
    $variation->set_manage_stock(true);
    $variation->set_stock_quantity($qty);
    $variation->set_stock_status($qty > 0 ? 'instock' : 'outofstock');
    $variation->save();
}
WC_Product_Variable::sync($variable->get_id());
$empty = new WC_Product_Simple();
$empty->set_name('CI PDP Sold Out');
$empty->set_slug('ci-pdp-sold-out');
$empty->set_status('publish');
$empty->set_regular_price('50000');
$empty->set_manage_stock(true);
$empty->set_stock_quantity(0);
$empty->set_stock_status('outofstock');
$empty->set_category_ids([$category]);
$empty->set_reviews_allowed(false);
$empty->save();
// One-picture product: the viewer must show no arrows, counter or thumbnails.
$single = new WC_Product_Simple();
$single->set_name('CI PDP Single Photo');
$single->set_slug('ci-pdp-single-photo');
$single->set_status('publish');
$single->set_regular_price('60000');
$single->set_manage_stock(true);
$single->set_stock_quantity(3);
$single->set_image_id($images[0]);
$single->set_category_ids([$category]);
$single->set_reviews_allowed(false);
$single->save();
// Product with a story: pictures are found by file name among its own attachments.
// Fuente-de-Agua-Transparente-para-Gatos is left out on purpose: the closing block must keep its text without a picture.
$story = new WC_Product_Simple();
$story->set_name('Fuente de agua para mascotas');
$story->set_slug('fuente-de-agua-para-mascotas');
$story->set_status('publish');
$story->set_regular_price('80900');
$story->set_manage_stock(true);
$story->set_stock_quantity(4);
$story->set_description('CI story product: the story replaces the native tabs.');
$story->set_category_ids([$category]);
$story->set_reviews_allowed(false);
$story->save();
$story_images = [];
foreach (['fuente-01', 'Fuente-de-Agua-Transparente-en-Primer-Plano', 'Perro-bebiendo-de-fuente-transparente', 'Fuente-de-agua-para-mascotas-desmontada-2'] as $stem) {
    $upload = wp_upload_bits($stem . '.webp', null, $bytes);
    if ($upload['error']) { throw new RuntimeException($upload['error']); }
    $id = wp_insert_attachment(['post_title'=>$stem, 'post_mime_type'=>'image/webp', 'post_status'=>'inherit'], $upload['file'], $story->get_id(), true);
    if (is_wp_error($id) || !$id) { throw new RuntimeException('Attachment creation failed.'); }
    wp_update_attachment_metadata($id, wp_generate_attachment_metadata($id, $upload['file']));
    update_post_meta($id, '_wp_attachment_image_alt', $stem);
    $story_images[] = $id;
}
$story->set_image_id($story_images[0]);
$story->set_gallery_image_ids(array_slice($story_images, 1));
$story->save();
// Two prices by payment method (qa/prepaid-price.mjs). Cash on delivery is the WooCommerce price.
$payTerm = wp_insert_term('CI QA Payments', 'product_cat', ['slug'=>'ci-qa-payments']);
if (is_wp_error($payTerm)) { throw new RuntimeException($payTerm->get_error_message()); }
foreach ([
    ['CI Pay Regular', 'ci-pay-regular', '99900', '', '89900'],
    ['CI Pay Sale Above', 'ci-pay-sale-above', '120000', '95000', '89900'],
    ['CI Pay Sale Below', 'ci-pay-sale-below', '120000', '85000', '89900'],
    ['CI Pay No Prepaid', 'ci-pay-none', '99900', '', ''],
] as [$name, $slug, $regular, $sale, $prepaid]) {
    $pay = new WC_Product_Simple();
    $pay->set_name($name);
    $pay->set_slug($slug);
    $pay->set_status('publish');
    $pay->set_regular_price($regular);
    if ($sale !== '') { $pay->set_sale_price($sale); }
    $pay->set_manage_stock(true);
    $pay->set_stock_quantity(50);
    $pay->set_image_id($images[0]);
    $pay->set_category_ids([(int) $payTerm['term_id']]);
    $pay->set_reviews_allowed(false);
    if ($prepaid !== '') { $pay->update_meta_data('_bakata_prepaid_price', $prepaid); }
    $pay->save();
}
// Native purchase forms retain their single call to action and destination.
$group = new WC_Product_Grouped();
$group->set_name('CI PDP Grouped');
$group->set_slug('ci-pdp-grouped');
$group->set_status('publish');
$group->set_children([$simple->get_id()]);
$group->save();
$external = new WC_Product_External();
$external->set_name('CI PDP External');
$external->set_slug('ci-pdp-external');
$external->set_status('publish');
$external->set_regular_price('50000');
$external->set_product_url(home_url('/qa-external-destination/'));
$external->set_button_text('Ver proveedor ficticio');
$external->save();
echo "Disposable product fixtures created.\n";
