<?php
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES')!=='1'
 || !in_array(wp_parse_url(home_url(),PHP_URL_HOST),['localhost','127.0.0.1'],true)) throw new RuntimeException('CI only');
$ledger=\Bakata\Core\Intelligence\ObservedCostReview::class;
$catalog=\Bakata\Core\Intelligence\VisibleCatalogPanel::class;
$ck=static function(bool $ok,string $label):void { if (!$ok) throw new RuntimeException('Cost return assertion: '.$label); };
$reject=static function(callable $fn):void {
    try { $fn(); } catch (InvalidArgumentException) { return; }
    throw new RuntimeException('Invalid result accepted');
};
$combined=stream_get_contents(STDIN,65537);
$ck(is_string($combined) && strlen($combined)<=65536,'bounded fixture');
$pair=json_decode($combined,true,16,JSON_THROW_ON_ERROR);
$envelope=$pair['unit'];
$raw=json_encode($envelope,JSON_THROW_ON_ERROR);
$campaignRaw=json_encode($pair['campaign'],JSON_THROW_ON_ERROR);
$v=json_decode($envelope['payload'],true,12,JSON_THROW_ON_ERROR);
$id=$v['identity'];$revision=$v['revision_id'];$now=time();
$binding=['observed_at'=>$v['observed_at'],'digest'=>$v['observation_digest']];
$admins=get_users(['role'=>'administrator','number'=>1,'fields'=>'ID']);
$ck(count($admins)===1,'administrator fixture');
$prior=get_current_user_id();
global $wpdb;
$table=$wpdb->prefix.'bakata_observed_cost_result';
$before=wp_count_posts('product');$orders=count(wc_get_orders(['limit'=>10,'return'=>'ids']));
try {
    wp_set_current_user(0);
    $reject(static fn()=>$ledger::acceptResult($raw,$now));
    $reject(static fn()=>$ledger::acceptCampaign($campaignRaw,$now));
    $reject(static fn()=>$ledger::currentResult($id,$binding,$revision,$now));
    wp_set_current_user((int)$admins[0]);
    $ck($ledger::currentResult($id,$binding,$revision,$now)===null,'initial missing');
    $bad=$envelope;$bad['mac']=str_repeat('0',64);
    $reject(static fn()=>$ledger::acceptResult(json_encode($bad,JSON_THROW_ON_ERROR),$now));
    $bad=$envelope;$bad['payload'].=' ';
    $reject(static fn()=>$ledger::acceptResult(json_encode($bad,JSON_THROW_ON_ERROR),$now));
    $key=getenv('BAKATA_COST_RETURN_KEY_HEX');
    $ck(is_string($key)&&preg_match('/\A[a-f0-9]{64}\z/D',$key)===1,'ephemeral fixture key');
    // Valid signature is not sufficient when binding or scope is wrong.
    foreach (['observation_digest'=>str_repeat('0',64),'commercial_authorized'=>true,
        'review_payload_sha256'=>str_repeat('0',64),'valid_until'=>$now+86400,'contribution_minor'=>'5540500'] as $field=>$value) {
        $bad=$v;$bad[$field]=$value;
        $payload=json_encode($bad,JSON_THROW_ON_ERROR);
        $signed=json_encode(['payload'=>$payload,'mac'=>hash_hmac('sha256',"bakata-cost-return-v1\0".$payload,hex2bin($key))],JSON_THROW_ON_ERROR);
        $reject(static fn()=>$ledger::acceptResult($signed,$now));
    }
    $ck($ledger::acceptResult($raw,$now)==='saved','accepted signed current result');
    $ck($ledger::acceptResult($raw,$now)==='replay','exact retry');
    $result=$ledger::currentResult($id,$binding,$revision,$now);
    $ck($result!==null && $result['contribution_minor']===5540500 && $result['unit_break_even_ad_cost_minor']===5540500,'current calculation');
    $ck($result['commercial_authorized']===false && $result['spend_authorized']===false && $result['dispatch_authorized']===false,'scope');
    $ck($ledger::currentResult($id,$binding,$revision,$v['valid_until'])===null,'expiry');
    $ck($ledger::currentResult($id,['observed_at'=>$binding['observed_at'],'digest'=>str_repeat('0',64)],$revision,$now)===null,'wrong capture');
    $wpdb->query($wpdb->prepare("UPDATE `$table` SET payload_sha256=%s WHERE revision_id=%s",str_repeat('0',64),$revision));
    $blocked=false;
    try { $ledger::currentResult($id,$binding,$revision,$now); } catch (RuntimeException) { $blocked=true; }
    $ck($blocked,'corrupt result blocked');
    $wpdb->query($wpdb->prepare("UPDATE `$table` SET payload_sha256=%s WHERE revision_id=%s",hash('sha256',$envelope['payload']),$revision));
    $ck($ledger::currentCampaign($id,$binding,$revision,$now)===null,'no campaign before import');
    $reject(static fn()=>$ledger::acceptCampaign($raw,$now)); // cross-domain replay
    $reject(static fn()=>$ledger::acceptResult($campaignRaw,$now));
    $badCampaign=$pair['campaign'];$badCampaign['mac']=str_repeat('0',64);
    $reject(static fn()=>$ledger::acceptCampaign(json_encode($badCampaign,JSON_THROW_ON_ERROR),$now));
    $ck($ledger::acceptCampaign($campaignRaw,$now)==='saved','signed campaign accepted');
    $ck($ledger::acceptCampaign($campaignRaw,$now)==='replay','campaign replay');
    $campaign=$ledger::currentCampaign($id,$binding,$revision,$now);
    $ck($campaign['campaign_status']==='blocked-by-assumptions','loss gate');
    $ck($campaign['scenarios']['base']['expected_net_test_floor_minor']===35048000,'base result');
    $ck($campaign['scenarios']['stress']['expected_net_test_floor_minor']===10926500,'stress result');
    $ck($campaign['scenarios']['stress']['max_orders_under_loss_cap']===8,'conditional volume');
    $ck($campaign['scenarios']['stress']['worst_case_test_loss_minor']===110000000,'worst loss');
    $ck($ledger::currentCampaign($id,$binding,$revision,$campaign['campaign_valid_until'])===null,'campaign expiration');
    $ck($ledger::currentCampaign($id,['observed_at'=>$binding['observed_at'],'digest'=>str_repeat('0',64)],$revision,$now)===null,'campaign capture binding');
    $review=$ledger::current($id,$now)['review'];
    $data=['variant_ref'=>$review['variant_ref'],'variant_evidence_ref'=>$review['variant_evidence_ref'],'inputs'=>$review['inputs']];
    $ck($ledger::revoke($id,$revision,'fixture-return-revocation',$now)==='revoked','revocation');
    $ck($ledger::currentResult($id,$binding,$revision,$now)===null,'revoked result hidden');
    $ck($ledger::currentCampaign($id,$binding,$revision,$now)===null,'revoked campaign hidden');
    $reject(static fn()=>$ledger::acceptCampaign($campaignRaw,$now));
    $reject(static fn()=>$ledger::acceptResult($raw,$now));
    $next=$ledger::record($id,$binding['observed_at'],$binding['digest'],$revision,$data,$now,$review['valid_until'])['revision_id'];
    $ck($next!==$revision && $ledger::currentResult($id,$binding,$next,$now)===null,'no inherited result');
    $ck($ledger::currentCampaign($id,$binding,$next,$now)===null,'no inherited campaign');
    $reject(static fn()=>$ledger::acceptResult($raw,$now));
    $ck((int)$wpdb->get_var("SELECT COUNT(*) FROM `$table`")===1,'immutable result history');
    $ck((array)wp_count_posts('product')===(array)$before && count(wc_get_orders(['limit'=>10,'return'=>'ids']))===$orders,'Woo unchanged');
    if (getenv('BAKATA_COST_EXECUTOR_FIXTURE')==='1') {
        $selection=['actor'=>(int)$admins[0],'packet'=>$ledger::project($id,$next,time()),
            'assumptions'=>json_decode($campaign['assumptions_payload'],true,12,JSON_THROW_ON_ERROR)];
    }
} finally { wp_set_current_user($prior); }
if (isset($selection)) echo json_encode($selection,JSON_THROW_ON_ERROR)."\n";
else echo "Signed economic return, live binding, revocation and supersession PASS\n";
