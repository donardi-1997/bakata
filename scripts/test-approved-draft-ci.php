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
    require_once WP_PLUGIN_DIR.'/bakata-core/src/Intelligence/FunnelReviewIdentity.php';
    $candidate=$preview['rows'][0]['candidate_id'];
    $action='accept-for-fixture-review';
    $pd=$preview['preview_digest'];
    $nonceAction=\Bakata\Core\Intelligence\FunnelReviewIdentity::nonceAction($pd,$candidate,$action);
    $nonce=wp_create_nonce($nonceAction);
    $capture=static fn(array $v,string $digest,string $id,string $act,string $n)=>
        \Bakata\Core\Intelligence\FunnelReviewIdentity::capture($v,$digest,$id,$act,$n);
    $intent=$capture($preview,$pd,$candidate,$action,$nonce);
    $challengeRaw=getenv('BAKATA_CI_BIF_CHALLENGE');
    if (is_string($challengeRaw)&&$challengeRaw!=='') {
        approved_ck(strlen($challengeRaw)<=8192);
        $challenge=json_decode($challengeRaw,true,12,JSON_THROW_ON_ERROR);
        approved_ck($challenge['schema']==='bakata-bif-ci-challenge-v1'
            && $challenge['run_id']===$preview['run_id']
            && $challenge['candidate_id']===$candidate
            && $challenge['preview_digest']===$pd
            && $challenge['wordpress_user_id']===get_current_user_id()
            && preg_match('/\A[0-9a-f]{64}\z/D',$challenge['nonce'])===1
            && preg_match('/\A[0-9a-f]{64}\z/D',$challenge['previous_sha256'])===1);
        $roundtrip=['schema'=>'bakata-bif-ci-receipt-v1','challenge'=>$challenge,'intent'=>$intent];
    }
    approved_ck($intent['wordpress_user_id']===$p['reviewer_id']
        && $intent['wordpress_principal_checked']===true && $intent['human_verified']===false
        && $intent['decision_persisted']===false && $intent['commercial_authorized']===false
        && $intent['spend_authorized']===false && $intent['execution_authorized']===false
        && $intent['woo_mutation']===false);
    approved_reject(fn()=>$capture($preview,$pd,$candidate,$action,'bad-nonce'));
    approved_reject(fn()=>$capture($preview,$pd,$candidate,'reject',$nonce));
    approved_reject(fn()=>$capture($preview,$pd,$candidate,'approve-for-draft-review',$nonce));
    $tampered=$preview; $tampered['hypothetical_direct_spend_minor']++;
    approved_reject(fn()=>$capture($tampered,$pd,$candidate,$action,$nonce));
    $observed=$preview; $observed['mode']='observed';
    approved_reject(fn()=>$capture($observed,$pd,$candidate,$action,$nonce));
    wp_set_current_user(0);
    approved_reject(fn()=>$capture($preview,$pd,$candidate,$action,$nonce));
    $sub=wp_insert_user(['user_login'=>'bif-ci-'.wp_generate_password(12,false,false),
        'user_pass'=>wp_generate_password(32),'role'=>'subscriber']);
    approved_ck(is_int($sub)&&$sub>0);
    wp_set_current_user($sub);
    $subNonce=wp_create_nonce($nonceAction);
    approved_reject(fn()=>$capture($preview,$pd,$candidate,$action,$subNonce));
    wp_set_current_user($p['reviewer_id']);
    approved_ck($counts()===$before);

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
if (isset($roundtrip)) echo 'BAKATA_BIF_CI_INTENT='.json_encode($roundtrip,JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES)."\n";
echo "BAKATA_CI_DRAFT_PRODUCT_ID=".$id."\n";
echo "BAKATA_CI_DRAFT_PERMALINK=".get_permalink($id)."\n";
echo "Ledger-derived approved draft remains inert in isolated WooCommerce.\n";
