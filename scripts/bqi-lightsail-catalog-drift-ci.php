<?php
declare(strict_types=1);
// Negative fixture mutations are confined to the disposable localhost CI stack.
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES') !== '1'
    || getenv('BAKATA_CI_EXTENDED_CATALOG') !== '1'
    || home_url() !== 'http://localhost:8080' || site_url() !== 'http://localhost:8080') {
    throw new RuntimeException('Disposable localhost fixture only');
}
$product = wc_get_product(wc_get_product_id_by_sku('QA-SYN-001'));
if (!$product) { throw new RuntimeException('Fixture missing'); }
switch (getenv('BAKATA_CI_DRIFT')) {
    case 'image':
        update_option('_bqi_ci_saved_image', (int)$product->get_image_id(), false);
        $product->set_image_id(0);
        $product->save();
        break;
    case 'restore-image':
        $id = (int)get_option('_bqi_ci_saved_image', 0);
        if ($id <= 0) { throw new RuntimeException('Fixture image missing'); }
        $product->set_image_id($id);
        $product->save();
        delete_option('_bqi_ci_saved_image');
        break;
    case 'category':
        update_option('_bqi_ci_saved_categories', $product->get_category_ids(), false);
        $product->set_category_ids([]);
        $product->save();
        break;
    case 'restore-category':
        $ids = get_option('_bqi_ci_saved_categories');
        if (!is_array($ids) || count($ids) !== 1) { throw new RuntimeException('Fixture category missing'); }
        $product->set_category_ids($ids);
        $product->save();
        delete_option('_bqi_ci_saved_categories');
        break;
    case 'collision':
        $foreign = new WC_Product_Simple();
        $foreign->set_sku('QA-UNOWNED-COLLISION');
        $foreign->set_name('[QA] Unowned collision fixture');
        $foreign->set_status('publish');
        $foreign->save();
        break;
    default:
        throw new RuntimeException('Unknown fixture mutation');
}
