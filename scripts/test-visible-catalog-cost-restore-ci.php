<?php
/** Synthetic recovery assertions only. The source and restored DB are read-only here. */
if (!defined('WP_CLI')||!WP_CLI||getenv('BAKATA_CI_FIXTURES')!=='1'
    ||!in_array(wp_parse_url(home_url(),PHP_URL_HOST),['localhost','127.0.0.1'],true)
    ||!in_array(DB_NAME,['bakata','bakata_cost_restore_ci'],true)
    ||DB_NAME!==getenv('BAKATA_RESTORE_EXPECTED_DB')) throw new RuntimeException('Fixture context required');
$ck=static function(bool $ok,string $label):void {
    if (!$ok) throw new RuntimeException('Restore assertion: '.$label);
};
$raw=stream_get_contents(STDIN,131073);
$ck(is_string($raw)&&strlen($raw)<=131072,'selection bound');
$selection=json_decode($raw,true,20,JSON_THROW_ON_ERROR);
$packet=$selection['packet'];$snapshot=$packet['snapshot'];
$id=$snapshot['identity'];$revision=$packet['revision_id'];
$binding=['observed_at'=>$snapshot['observed_at'],'digest'=>$snapshot['observation_digest']];
$ck(is_int($selection['actor'])&&$selection['actor']>0,'actor');
wp_set_current_user($selection['actor']);
$ck(current_user_can(\Bakata\Core\Intelligence\AdminPanel::CAPABILITY),'capability');
$ledger=\Bakata\Core\Intelligence\ObservedCostReview::class;
$row=\Bakata\Core\Intelligence\VisibleCatalogPanel::observedLatest($id);
$ck($row!==null&&$row['observed_at']===$binding['observed_at']&&$row['digest']===$binding['digest'],'catalog binding');
$ck(json_decode($row['payload'],true,12,JSON_THROW_ON_ERROR)['external_id']==='999999981','fixture identity');
$now=time();
$current=$ledger::current($id,$now,$binding);
$ck($current['status']==='recorded'&&$current['revision_id']===$revision,'current revision');
$unit=$ledger::currentResult($id,$binding,$revision,$now);
$campaign=$ledger::currentCampaign($id,$binding,$revision,$now);
$ck($unit!==null&&$campaign!==null,'both current projections');
$ck($unit['status']==='scenario-prepared'&&$campaign['campaign_status']==='blocked-by-assumptions','economic states');
foreach ([$unit,$campaign] as $result) {
    foreach (['commercial_authorized','dispatch_authorized','spend_authorized'] as $flag)
        $ck($result[$flag]===false,'scope');
}
$history=$ledger::history($id);
$ck(count($history)===5&&$history[0]['revision_id']===$revision,'review history');
$revoked=$history[1];
$ck($revoked['revoked_at']!==null&&$revoked['revocation_ref']==='fixture-return-revocation','revocation retained');
$ck($ledger::currentResult($id,$binding,$revoked['revision_id'],$now)===null
    &&$ledger::currentCampaign($id,$binding,$revoked['revision_id'],$now)===null,'revoked hidden');
$ck($ledger::currentResult($id,$binding,$revision,$unit['valid_until'])===null
    &&$ledger::currentCampaign($id,$binding,$revision,$campaign['campaign_valid_until'])===null,'expired hidden');
global $wpdb;
$tables=[];
foreach (['bakata_observed_cost_review'=>5,'bakata_observed_cost_result'=>2,'bakata_observed_campaign_result'=>2] as $suffix=>$count) {
    $table=$wpdb->prefix.$suffix;
    $ck(preg_match('/\A[A-Za-z0-9_]{1,64}\z/D',$table)===1,'table identifier');
    $rows=$wpdb->get_results("SELECT * FROM `$table` ORDER BY revision_id",ARRAY_A);
    $ck(is_array($rows)&&$wpdb->last_error===''&&count($rows)===$count,'table count');
    foreach ($rows as $stored)
        $ck(hash_equals($stored['payload_sha256'],hash('sha256',$stored['payload'])),'stored payload digest');
    $tables[$suffix]=['rows'=>$count,'sha256'=>hash('sha256',json_encode($rows,JSON_THROW_ON_ERROR))];
}
echo json_encode(['database'=>DB_NAME,'tables'=>$tables,'revoked_hidden'=>true,'expiry_hidden'=>true,
    'unit_sha256'=>hash('sha256',json_encode($unit,JSON_THROW_ON_ERROR)),
    'campaign_sha256'=>hash('sha256',json_encode($campaign,JSON_THROW_ON_ERROR))],JSON_THROW_ON_ERROR)."\n";
