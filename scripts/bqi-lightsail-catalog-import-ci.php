<?php
declare(strict_types=1);
// Disposable localhost CI only. Intentionally no QA-live execution mode.
function bqi_check(bool $ok, string $reason): void {
    if (!$ok) { throw new RuntimeException($reason); }
}
bqi_check(defined('WP_CLI') && WP_CLI && getenv('BAKATA_CI_EXTENDED_CATALOG') === '1'
    && getenv('BAKATA_CI_FIXTURES') === '1'
    && home_url() === 'http://localhost:8080' && site_url() === 'http://localhost:8080'
    && function_exists('wc_get_products') && get_woocommerce_currency() === 'COP',
    'Disposable localhost WooCommerce fixture only');
bqi_check(!wc_get_orders(['limit'=>1,'return'=>'ids','status'=>array_merge(array_keys(wc_get_order_statuses()),['checkout-draft'])]), 'Expected zero orders');
$marker = '_bakata_qa_extended_fixture_v1';
$baselineMarker = '_bqi_ci_baseline_fixture';
$baselineIds = get_option('_bqi_ci_baseline_ids');
bqi_check(is_array($baselineIds) && count($baselineIds) === 3, 'Missing disposable baseline fixture');
$baselineKeys = array_keys($baselineIds);
sort($baselineKeys);
bqi_check($baselineKeys === ['QA-SYN-001','QA-SYN-002','QA-SYN-003']
    && count(array_unique(array_map('intval', array_values($baselineIds)))) === 3
    && min(array_map('intval', array_values($baselineIds))) > 0, 'Invalid disposable baseline fixture');
$plan = json_decode(file_get_contents('/qa-fixture/catalog-plan.json'), true, 512, JSON_THROW_ON_ERROR);
$source = json_decode(file_get_contents('/bakata-ci/infra/bqi-lightsail/catalog/extended.json'), true, 512, JSON_THROW_ON_ERROR);
$hashes = $plan['media_sha256'] ?? [];
unset($plan['media_sha256']);
bqi_check($source === $plan && count($hashes) === 12 && count($plan['products']) === 12, 'Fixture contract mismatch');
$expected = [];
foreach ($plan['products'] as $p) {
    $expected[$p['sku']] = ['type'=>$p['variants'] ? 'variable' : 'simple', 'parent'=>null];
    foreach ($p['variants'] as $v) { $expected[$v['sku']] = ['type'=>'variation','parent'=>$p['sku']]; }
    $file = '/qa-fixture/media/'.$p['media'];
    bqi_check(is_file($file) && !is_link($file) && hash_file('sha256',$file) === ($hashes[$p['media']] ?? null), 'Fixture image integrity');
    $size = getimagesize($file);
    bqi_check(is_array($size) && $size[0] === 640 && $size[1] === 480 && $size[2] === IMAGETYPE_PNG, 'Expected local PNG');
}
// Never adopt a product based on SKU alone; refuse a non-fixture or duplicate.
$ids = get_posts(['post_type'=>['product','product_variation'],'post_status'=>'any','posts_per_page'=>-1,'fields'=>'ids']);
$existing = [];
$baselinePending = [];
foreach ($ids as $id) {
    $product = wc_get_product($id);
    bqi_check($product instanceof WC_Product, 'Unknown product');
    $sku = $product->get_sku();
    $isBaseline = isset($baselineIds[$sku]) && (int)$baselineIds[$sku] === (int)$id
        && $product->get_meta($baselineMarker, true) === $sku;
    bqi_check(isset($expected[$sku]) && !isset($existing[$sku])
        && ($product->get_meta($marker, true) === $sku || $isBaseline)
        && $product->get_type() === $expected[$sku]['type'],
        'Non-fixture, duplicate or incompatible SKU');
    if ($isBaseline && $product->get_meta($marker, true) !== $sku) { $baselinePending[$sku] = true; }
    if ($expected[$sku]['parent'] !== null) {
        $parent = wc_get_product($product->get_parent_id());
        bqi_check($parent && $parent->get_sku() === $expected[$sku]['parent'], 'Variant parent mismatch');
    }
    $existing[$sku] = $product->get_id();
}
foreach ($expected as $sku=>$e) {
    $lookup = wc_get_product_id_by_sku($sku);
    bqi_check((int)$lookup === (int)($existing[$sku] ?? 0), 'SKU lookup collision');
}
foreach ($baselineIds as $sku=>$id) {
    bqi_check(isset($existing[$sku]) && (int)$existing[$sku] === (int)$id, 'Baseline fixture missing');
}
$terms = [];
foreach ($plan['categories'] as $c) {
    $slug = 'qa-'.$c['slug'];
    $term = get_term_by('slug',$slug,'product_cat');
    if ($term) {
        bqi_check(get_term_meta($term->term_id,$marker,true) === $slug && $term->name === $c['name'] && (int)$term->parent === 0, 'Category collision');
        $terms[$c['slug']] = (int)$term->term_id;
    }
}
$media = [];
$attachments = get_posts(['post_type'=>'attachment','post_status'=>'any','posts_per_page'=>-1,'fields'=>'ids']);
foreach ($attachments as $id) {
    $sku = get_post_meta($id,$marker,true);
    // The standard WooCommerce installation creates one placeholder attachment.
    // Accept only that exact native option/file, never adopt or modify it.
    if ($sku === '' && (int)$id === (int)get_option('woocommerce_placeholder_image',0)) {
        $original = get_attached_file($id);
        $native = WC()->plugin_path().'/assets/images/placeholder-attachment.webp';
        $uploads = wp_upload_dir();
        bqi_check(is_string($original) && $original === $uploads['basedir'].'/woocommerce-placeholder.webp'
            && get_post_mime_type($id) === 'image/webp'
            && is_file($original) && !is_link($original) && is_file($native)
            && hash_file('sha256',$original) === hash_file('sha256',$native), 'Unexpected native placeholder');
        continue;
    }
    bqi_check(is_string($sku) && isset($expected[$sku]) && $expected[$sku]['parent'] === null
        && !isset($media[$sku]) && get_post_mime_type($id)==='image/png', 'Non-fixture or duplicate attachment');
    $original = get_attached_file($id);
    bqi_check(is_string($original) && is_file($original)
        && hash_file('sha256',$original) === ($hashes[$sku.'.png'] ?? null), 'Attachment drift');
    $media[$sku] = (int)$id;
}
$counts = ['created_products'=>0,'created_variations'=>0,'created_categories'=>0,'created_media'=>0,'enriched_baseline'=>0];
// All existing rows validated before any mutation. Repeated imports verify, not overwrite.
foreach ($plan['products'] as $p) {
    if (!isset($existing[$p['sku']])) { continue; }
    $product = wc_get_product($existing[$p['sku']]);
    $sku = $p['sku'];
    if (isset($baselinePending[$sku])) {
        $categoryIds = array_map('intval', $product->get_category_ids());
        $defaultCategory = (int)get_option('default_product_cat', 0);
        bqi_check($p['baseline'] && $product->get_name() === $p['name']
            && $product->get_description() === $p['description']
            && $product->get_status() === 'publish' && (int)$product->get_image_id() === 0
            && ($categoryIds === [] || ($defaultCategory > 0 && $categoryIds === [$defaultCategory]))
            && $product->get_manage_stock() && $product->get_stock_quantity() === $p['stock']
            && $product->get_regular_price() === (string)$p['regular_price_cop']
            && $product->get_sale_price() === '' && $product->get_stock_status() === 'instock',
            'Baseline fixture drift');
        continue;
    }
    bqi_check(isset($terms[$p['category']], $media[$sku]), 'Existing product drift: missing fixture references');
    bqi_check($product->get_name() === $p['name'], 'Existing product drift: name');
    bqi_check($product->get_status() === 'publish', 'Existing product drift: status');
    bqi_check($product->get_description() === $p['description'], 'Existing product drift: description');
    // WooCommerce may hydrate attachment IDs as decimal strings; compare the
    // exact canonical ID, not the PHP scalar type or a permissive integer cast.
    bqi_check((string)$product->get_image_id() === (string)$media[$sku], 'Existing product drift: image identity');
    bqi_check($product->get_category_ids() === [$terms[$p['category']]], 'Existing product drift: category identity');
    if (!$p['variants']) {
        bqi_check($product->get_manage_stock() && $product->get_stock_quantity() === $p['stock']
            && $product->get_regular_price() === (string)$p['regular_price_cop']
            && $product->get_sale_price() === ($p['sale_price_cop'] === null ? '' : (string)$p['sale_price_cop'])
            && $product->get_stock_status() === ($p['stock']>0?'instock':'outofstock'), 'Existing simple drift');
    } else {
        $attrs = $product->get_attributes();
        bqi_check(isset($attrs['formato-qa']) && $attrs['formato-qa']->get_variation()
            && $attrs['formato-qa']->get_options() === ['A','B'], 'Existing variable attribute drift');
        foreach ($p['variants'] as $v) {
            if (!isset($existing[$v['sku']])) { continue; }
            $variant = wc_get_product($existing[$v['sku']]);
            bqi_check($variant->get_status() === 'publish' && $variant->get_manage_stock()
                && $variant->get_stock_quantity() === $v['stock']
                && $variant->get_regular_price() === (string)$v['price_cop']
                && $variant->get_attributes() === ['formato-qa'=>$v['attribute']]
                && $variant->get_stock_status() === ($v['stock']>0?'instock':'outofstock'), 'Existing variation drift');
        }
    }
}
// Fixture only: block WordPress HTTP and email even if a plugin hook attempts them.
add_filter('pre_http_request', static fn()=>new WP_Error('bqi_fixture_offline','External HTTP disabled'), PHP_INT_MAX);
add_filter('pre_wp_mail', static fn()=>false, PHP_INT_MAX);
add_filter('woocommerce_available_payment_gateways', static fn()=>[], PHP_INT_MAX);
require_once ABSPATH.'wp-admin/includes/file.php';
require_once ABSPATH.'wp-admin/includes/media.php';
require_once ABSPATH.'wp-admin/includes/image.php';
foreach ($plan['categories'] as $c) {
    if (isset($terms[$c['slug']])) { continue; }
    $slug = 'qa-'.$c['slug'];
    $result = wp_insert_term($c['name'],'product_cat',['slug'=>$slug]);
    bqi_check(!is_wp_error($result),'Category creation failed');
    $id=(int)$result['term_id'];
    bqi_check((bool)add_term_meta($id,$marker,$slug,true),'Category marker failed');
    $terms[$c['slug']]=$id;
    $counts['created_categories']++;
}
foreach ($plan['products'] as $p) {
    $sku=$p['sku'];
    if (!isset($media[$sku])) {
        $tmp=wp_tempnam($p['media']);
        bqi_check(is_string($tmp) && copy('/qa-fixture/media/'.$p['media'],$tmp),'Image staging failed');
        try {
            $id=media_handle_sideload(['name'=>$p['media'],'tmp_name'=>$tmp],0,$p['name']);
            bqi_check(!is_wp_error($id),'Local media import failed');
            bqi_check((bool)add_post_meta((int)$id,$marker,$sku,true),'Media marker failed');
            update_post_meta((int)$id,'_wp_attachment_image_alt',$p['name'].' — imagen abstracta de prueba');
            $media[$sku]=(int)$id;
            $counts['created_media']++;
        } finally { if (is_file($tmp)) { unlink($tmp); } }
    }
    if (isset($baselinePending[$sku])) {
        $product = wc_get_product($existing[$sku]);
        $product->set_image_id($media[$sku]);
        $product->set_category_ids([$terms[$p['category']]]);
        $product->update_meta_data($marker, $sku);
        bqi_check((int)$product->save() === (int)$baselineIds[$sku], 'Baseline ID changed');
        $counts['enriched_baseline']++;
    }
    if (!isset($existing[$sku])) {
        $product=$p['variants'] ? new WC_Product_Variable() : new WC_Product_Simple();
        $product->set_name($p['name']);
        $product->set_sku($sku);
        $product->set_status('publish');
        $product->set_catalog_visibility('visible');
        $product->set_description($p['description']);
        $product->set_image_id($media[$sku]);
        $product->set_category_ids([$terms[$p['category']]]);
        $product->set_featured(in_array($sku,['QA-SYN-001','QA-SYN-005'],true));
        if (!$p['variants']) {
            $product->set_regular_price((string)$p['regular_price_cop']);
            $product->set_sale_price($p['sale_price_cop']===null?'':(string)$p['sale_price_cop']);
            $product->set_manage_stock(true);
            $product->set_stock_quantity($p['stock']);
            $product->set_stock_status($p['stock']>0?'instock':'outofstock');
        } else {
            $attribute=new WC_Product_Attribute();
            $attribute->set_name('Formato QA');
            $attribute->set_options(['A','B']);
            $attribute->set_visible(true);
            $attribute->set_variation(true);
            $product->set_attributes([$attribute]);
            $product->set_manage_stock(false);
        }
        $product->update_meta_data($marker,$sku);
        $existing[$sku]=(int)$product->save();
        bqi_check($existing[$sku]>0,'Product creation failed');
        $counts['created_products']++;
    }
    $changed=false;
    foreach ($p['variants'] as $v) {
        if (isset($existing[$v['sku']])) { continue; }
        $variant=new WC_Product_Variation();
        $variant->set_parent_id($existing[$sku]);
        $variant->set_sku($v['sku']);
        $variant->set_status('publish');
        $variant->set_attributes(['formato-qa'=>$v['attribute']]);
        $variant->set_regular_price((string)$v['price_cop']);
        $variant->set_manage_stock(true);
        $variant->set_stock_quantity($v['stock']);
        $variant->set_stock_status($v['stock']>0?'instock':'outofstock');
        $variant->update_meta_data($marker,$v['sku']);
        $existing[$v['sku']]=(int)$variant->save();
        bqi_check($existing[$v['sku']]>0,'Variation creation failed');
        $counts['created_variations']++;
        $changed=true;
    }
    if ($changed) { WC_Product_Variable::sync($existing[$sku]); }
}
bqi_check(count($existing)===14 && count($terms)===4 && count($media)===12,'Fixture counts');
$variable=wc_get_product($existing['QA-SYN-011']);
bqi_check(count($variable->get_children())===2 && $variable->is_in_stock(),'Variable stock/children');
bqi_check(!wc_get_orders(['limit'=>1,'return'=>'ids','status'=>array_merge(array_keys(wc_get_order_statuses()),['checkout-draft'])]),'Unexpected order');
ksort($existing);ksort($terms);ksort($media);
ksort($baselineIds);
echo 'BQI_CATALOG_RECEIPT '.json_encode(['counts'=>$counts,'products'=>12,'variations'=>2,'categories'=>4,'media'=>12,'baseline_ids'=>$baselineIds,'identity_digest'=>hash('sha256',json_encode([$existing,$terms,$media],JSON_THROW_ON_ERROR))],JSON_THROW_ON_ERROR).PHP_EOL;
