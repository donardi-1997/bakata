<?php
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES')!=='1'
 || !in_array(wp_parse_url(home_url(),PHP_URL_HOST),['localhost','127.0.0.1'],true)) throw new RuntimeException('CI only');
$ledger=\Bakata\Core\Intelligence\ObservedCostReview::class;
$catalog=\Bakata\Core\Intelligence\VisibleCatalogPanel::class;
global $wpdb;
$t=$wpdb->prefix.'bakata_observed_cost_review';
if ($wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s',$wpdb->esc_like($t)))!==null) throw new RuntimeException('Fixture table already exists');
$ck=static function(bool $ok,string $label):void { if (!$ok) throw new RuntimeException('Cost review assertion: '.$label); };
$reject=static function(callable $fn):void {
    try { $fn(); } catch (InvalidArgumentException) { return; }
    throw new RuntimeException('Invalid review operation accepted');
};
$before=wp_count_posts('product');$orders=count(wc_get_orders(['limit'=>10,'return'=>'ids']));
$admins=get_users(['role'=>'administrator','number'=>1,'fields'=>'ID']);
$ck(count($admins)===1,'administrator fixture');
$form=\Bakata\Core\Intelligence\ObservedCostReviewPanel::class;
$ck($form::minor('')===null && $form::minor('0')===0 && $form::minor('129900.01')===12990001,'exact COP parse');
$ck($form::minor('5.25',true)===525 && $form::minor('100',true)===10000,'exact bps parse');
foreach (['1,000','1e2','-1','01','1.001',' 1','10000000000.01'] as $badAmount)
    $reject(static fn()=>$form::minor($badAmount));
$reject(static fn()=>$form::minor('100.01',true));
$prior=get_current_user_id();
$now=time()-10;
$raw=['schema'=>'bakata-dropify-visible-v1','captured_at'=>gmdate('Y-m-d\TH:i:s',$now).'.000Z',
 'rows'=>[['external_id'=>'999999981','sku'=>'COST-CI-1','title'=>'Cost review fixture','display_price'=>'12000',
 'suggested_price'=>'39900','display_stock'=>'10','category'=>'Fixture','warehouse'=>'Fixture','store'=>'Cost review fixture']]];
$row=$catalog::decode(json_encode($raw,JSON_THROW_ON_ERROR),$now)[0];
$catalog::persist([$row],(int)$admins[0]);
$id=$row['identity'];$at=$row['observed_at'];$digest=$row['digest'];$until=$now+3600;
$input=['variant_ref'=>'variant-fixture','variant_evidence_ref'=>'fixture-variant-review','inputs'=>[]];
foreach (['sale_price_minor'=>12990000,'supplier_cost_minor'=>4500000,'shipping_minor'=>1800000,
 'fixed_fee_minor'=>0,'return_reserve_minor'=>300000,'other_cost_minor'=>null,'variable_deduction_bps'=>500] as $k=>$v)
    $input['inputs'][$k]=['value'=>$v,'evidence_ref'=>$v===null?null:'fixture-'.$k];
try {
    wp_set_current_user(0);
    $reject(static fn()=>$ledger::record($id,$at,$digest,'',$input,$now,$until));
    $reject(static fn()=>$ledger::current($id,$now));
    $reject(static fn()=>$ledger::history($id));
    $reject(static fn()=>$ledger::project($id,str_repeat('a',64),$now));
    $reject(static fn()=>$ledger::revoke($id,str_repeat('a',64),'reason',$now));
    wp_set_current_user((int)$admins[0]);
    $ck($ledger::current($id,$now)['status']==='missing','initial missing');
    $ck($ledger::history($id)===[],'empty history');
    $bad=$input;$bad['reviewer_ref']='spoof';
    $reject(static fn()=>$ledger::record($id,$at,$digest,'',$bad,$now,$until));
    $bad=$input;$bad['inputs']['shipping_minor']=['value'=>true,'evidence_ref'=>'fixture'];
    $reject(static fn()=>$ledger::record($id,$at,$digest,'',$bad,$now,$until));
    $bad=$input;$bad['inputs']['other_cost_minor']['evidence_ref']='invented';
    $reject(static fn()=>$ledger::record($id,$at,$digest,'',$bad,$now,$until));
    $reject(static fn()=>$ledger::record($id,$at,str_repeat('0',64),'',$input,$now,$until));
    $reject(static fn()=>$ledger::record($id,$at,$digest,'',$input,$now,$now+86401));
    $first=$ledger::record($id,$at,$digest,'',$input,$now,$until);
    $ck($first['status']==='saved','first');
    $r1=$first['revision_id'];
    $ck($ledger::record($id,$at,$digest,'',$input,$now+1,$until)===['status'=>'replay','revision_id'=>$r1],'idempotent replay');
    $read=$ledger::current($id,$now+1);
    $ck($read['status']==='recorded' && $read['review']['review_ref']===$r1,'current exact');
    $ck($read['review']['reviewer_ref']==='wp-user-'.(int)$admins[0] && $read['review']['reviewed_at']===$now,'server actor and time');
    $ck($read['review']['inputs']['fixed_fee_minor']['value']===0 && $read['review']['inputs']['other_cost_minor']['value']===null,'zero versus unknown');
    $ck($ledger::current($id,$until)['status']==='expired' && $ledger::current($id,$until)['review']===null,'exclusive expiry');
    $changed=$input;$changed['inputs']['other_cost_minor']=['value'=>200000,'evidence_ref'=>'fixture-other'];
    $reject(static fn()=>$ledger::record($id,$at,$digest,'',$changed,$now+2,$until));
    $r2=$ledger::record($id,$at,$digest,$r1,$changed,$now+2,$until)['revision_id'];
    $ck($r2!==$r1 && $ledger::current($id,$now+2)['revision_id']===$r2,'supersession');
    $ck($ledger::revoke($id,$r2,'fixture-correction',$now+3)==='revoked','revoke');
    $ck($ledger::revoke($id,$r2,'fixture-correction',$now+4)==='replay','revocation replay');
    $reject(static fn()=>$ledger::revoke($id,$r2,'different-reason',$now+4));
    $ck($ledger::current($id,$now+4)===['status'=>'revoked','revision_id'=>$r2,'review'=>null],'no fallback');
    $ck($ledger::record($id,$at,$digest,$r1,$changed,$now+4,$until)['status']==='replay','replay does not reactivate');
    $ck($ledger::current($id,$now+4)['status']==='revoked','still revoked');
    $r3=$ledger::record($id,$at,$digest,$r2,$changed,$now+5,$until)['revision_id'];
    $ck($ledger::current($id,$now+5)['revision_id']===$r3,'explicit successor');
    $reject(static fn()=>$ledger::project($id,$r3,$now+5));
    $intent=\Bakata\Core\Intelligence\ObservedResearchRequest::class;
    $ck($intent::request($id,$at,$digest,(int)$admins[0],$now+5)==='saved','local intent');
    $reject(static fn()=>$ledger::project($id,$r1,$now+5));
    $reject(static fn()=>$ledger::project($id,$r2,$now+5));
    $reject(static fn()=>$ledger::project($id,$r3,$until));
    $packet=$ledger::project($id,$r3,time());
    $ck($packet['schema']==='bakata-local-cost-handoff-v1' && $packet['revision_id']===$r3,'projection');
    $ck(hash('sha256',$packet['review_payload'])===$packet['review_payload_sha256'],'exact stored bytes');
    $ck($packet['snapshot']['observation_digest']===$digest && $packet['snapshot']['payload']===$row['payload'],'observation binding');
    $ck($packet['commercial_authorized']===false && $packet['dispatch_authorized']===false && $packet['spend_authorized']===false,'no approval');

    $h=$ledger::history($id);
    $ck(count($h)===3 && $h[0]['revision_id']===$r3 && $h[1]['revocation_ref']==='fixture-correction' && $h[2]['revision_id']===$r1,'history');
    $ck(!isset($h[0]['payload']) && $h[1]['review']['review_ref']===$r2,'history retains review');
    // Refuse a corrupt stored payload rather than falling back.
    $wpdb->query($wpdb->prepare("UPDATE `$t` SET payload_sha256=%s WHERE revision_id=%s",str_repeat('0',64),$r3));
    $blocked=false;
    try { $ledger::current($id,$now+5); } catch (RuntimeException) { $blocked=true; }
    $ck($blocked,'corrupt payload blocked');
    $wpdb->query($wpdb->prepare("UPDATE `$t` SET payload_sha256=%s WHERE revision_id=%s",$h[0]['payload_sha256'],$r3));
    $raw['captured_at']=gmdate('Y-m-d\TH:i:s',$now+6).'.000Z';
    $catalog::persist($catalog::decode(json_encode($raw,JSON_THROW_ON_ERROR),$now+6),(int)$admins[0]);
    $ck($ledger::current($id,$now+6)['status']==='missing','new capture no inherited review');
    $reject(static fn()=>$ledger::current($id,$now+6,['observed_at'=>$at,'digest'=>$digest]));
    $reject(static fn()=>$ledger::record($id,$at,$digest,$r3,$changed,$now+6,$until));
    $ck(count($ledger::history($id))===3,'history retained after capture');
    $reject(static fn()=>$ledger::project($id,$r3,$now+6));
    // Export a current successor for the cross-process return fixture. The old
    // packet above remains useful for the supersession assertions only.
    if (getenv('BAKATA_COST_PACKET_FIXTURE')==='1') {
        $clock=time();
        $fresh=$catalog::observedLatest($id);
        $r4=$ledger::record($id,$fresh['observed_at'],$fresh['digest'],'',$changed,$clock,$clock+1800)['revision_id'];
        $ck($intent::request($id,$fresh['observed_at'],$fresh['digest'],(int)$admins[0],$clock)==='saved','current intent');
        $packet=$ledger::project($id,$r4,$clock);
    }
    $ck((array)wp_count_posts('product')===(array)$before && count(wc_get_orders(['limit'=>10,'return'=>'ids']))===$orders,'Woo unchanged');
} finally { wp_set_current_user($prior); }
if (getenv('BAKATA_COST_PACKET_FIXTURE')==='1') {
    echo json_encode($packet,JSON_THROW_ON_ERROR)."\n";
} else echo "Observed cost review persistence, access, revision CAS, revocation, history and projection PASS\n";
