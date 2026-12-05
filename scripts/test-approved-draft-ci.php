<?php
declare(strict_types=1);
use Bakata\Core\Intelligence\ApprovedDraftSandbox;
function approved_ck(bool $ok): void { if (!$ok) throw new RuntimeException('Approved draft assertion failed.'); }
function approved_reject(callable $fn): void {
    try { $fn(); } catch (Throwable $e) { return; }
    throw new RuntimeException('Unexpected draft creation.');
}
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES')!=='1'
    || !in_array(wp_parse_url(home_url(),PHP_URL_HOST),['localhost','127.0.0.1'],true)) {
    throw new RuntimeException('Isolated fixture required.');
}
require_once WP_PLUGIN_DIR.'/bakata-core/src/Intelligence/ApprovedDraftSandbox.php';
$raw=getenv('BAKATA_CI_APPROVED_DRAFT');
approved_ck(is_string($raw) && strlen($raw)>0);
$d=json_decode($raw,true,12,JSON_THROW_ON_ERROR);
$p=$d['plan']; $digest=$d['plan_sha256'];
$service=new ApprovedDraftSandbox();
$previous=get_current_user_id();
try {
    wp_set_current_user(0);
    approved_reject(fn()=>$service->create($raw,$digest));
    wp_set_current_user($p['reviewer_id']);
    approved_reject(fn()=>$service->create($raw,str_repeat('0',64)));
    // BIF profitability and a matching external ID are not a draft approval.
    $bifRaw=getenv('BAKATA_CI_BIF_PREVIEW');
    approved_ck(is_string($bifRaw) && strlen($bifRaw)>0 && strlen($bifRaw)<=32768);
    $bif=json_decode($bifRaw,true,16,JSON_THROW_ON_ERROR);
    $preview=$bif['preview']; $wrapped=$bif['wrapped_draft'];
    approved_ck($preview['schema']==='bakata-bif-experiment-preview-v1'
        && $preview['mode']==='synthetic' && $preview['commercial_authorized']===false
        && $preview['execution_authorized']===false && $preview['woo_mutation']===false
        && $preview['hypothetical_budget_respected']===true
        && count($preview['rows'])===1 && $preview['rows'][0]['candidate_id']==='synthetic:dropify:7:'.$p['external_id']
        && $preview['rows'][0]['campaign']['status']==='scenario-review-ready'
        && $preview['rows'][0]['draft']['proposed_price_minor']===$p['economics']['sale_price_minor']
        && $preview['rows'][0]['approved']===false && $preview['rows'][0]['eligible_for_test']===false
        && $wrapped['plan']===$preview['rows'][0]['draft']);
    global $wpdb;
    // CI-only readback: count all product rows, including hidden drafts, and
    // receipt options. A failed gate must not reserve an import or create a SKU.
    $counts=static fn():array=>[
        (int)$wpdb->get_var("SELECT COUNT(*) FROM {$wpdb->posts} WHERE post_type='product'"),
        (int)$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM {$wpdb->options} WHERE option_name LIKE %s",$wpdb->esc_like('bk_approved_draft_').'%')),
    ];
    $before=$counts();
    approved_reject(fn()=>$service->create(json_encode($preview,JSON_THROW_ON_ERROR),$preview['preview_digest']));
    approved_reject(fn()=>$service->create(json_encode($wrapped,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES),$wrapped['plan_sha256']));
    approved_ck($counts()===$before);
    $id=$service->create($raw,$digest);
    $after=$counts();
    approved_ck($after===[$before[0]+1,$before[1]+1]);
    $product=wc_get_product($id);
    approved_ck($product instanceof WC_Product_Simple && $product->get_status()==='draft'
        && $product->get_catalog_visibility()==='hidden' && !$product->is_purchasable()
        && $product->get_price()==='' && $product->get_stock_quantity()===0 && !$product->is_in_stock()
        && !$product->backorders_allowed() && $product->get_category_ids()===[$p['category_id']]
        && $product->get_meta('_bakata_commercial_decision_sha256')===$p['decision_sha256']);
    approved_reject(fn()=>$service->create($raw,$digest));
    approved_ck((int)wc_get_product_id_by_sku($product->get_sku())===$id && $counts()===$after);
} finally { wp_set_current_user($previous); }
echo "Ledger-derived approved draft remains inert in isolated WooCommerce.\n";
