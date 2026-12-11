<?php
/* CI-only cross-runtime fixture: export an unreceived exact snapshot or receive signed fixture. */
if (!defined('WP_CLI')||!WP_CLI||getenv('BAKATA_CI_FIXTURES')!=='1'
    ||!in_array(wp_parse_url(home_url(),PHP_URL_HOST),['localhost','127.0.0.1'],true))
    throw new RuntimeException('CI only');
require_once WP_PLUGIN_DIR.'/bakata-core/src/Intelligence/ObservedMarketReturn.php';
require_once WP_PLUGIN_DIR.'/bakata-core/src/Intelligence/ObservedMarketFixtureReceipt.php';
$receipt=\Bakata\Core\Intelligence\ObservedMarketFixtureReceipt::class;
$request=\Bakata\Core\Intelligence\ObservedResearchRequest::class;
$actor=get_users(['role'=>'administrator','number'=>1,'fields'=>'ID']);
if (count($actor)!==1) throw new RuntimeException('Fixture administrator');
wp_set_current_user((int)$actor[0]);
$now=time()+30; // Existing persistence fixture uses a synthetic clock up to +10s.
$fixtureClock=getenv('BAKATA_MARKET_FIXTURE_CLOCK');
if ($fixtureClock!==false) {
    if (!preg_match('/\A[0-9]{1,10}\z/D',$fixtureClock)||abs((int)$fixtureClock-$now)>60)
        throw new RuntimeException('Fixture clock');
    $now=(int)$fixtureClock;
}
if (getenv('BAKATA_MARKET_FIXTURE_MODE')==='export') {
    for ($page=1;$page<=2;$page++) {
        foreach ($request::pilotPlan($page,$now)['pending'] as $item) {
            if ($receipt::inspect($item['request_id'],$now)!==null) continue;
            $snapshot=$request::snapshot($item['identity'],$now);
            if ($snapshot===null||$snapshot['request_id']!==$item['request_id']) continue;
            echo json_encode(['snapshot'=>$snapshot,'now'=>$now],JSON_THROW_ON_ERROR);
            return;
        }
    }
    throw new RuntimeException('No unreceived fixture snapshot');
}
$mode=getenv('BAKATA_MARKET_FIXTURE_MODE');
if ($mode==='inspect') {
    $id=stream_get_contents(STDIN,65);
    if (!is_string($id)||!preg_match('/\A[a-f0-9]{64}\z/D',$id)) throw new RuntimeException('Fixture request');
    echo json_encode($receipt::inspect($id,$now),JSON_THROW_ON_ERROR);
    return;
}
if (!in_array($mode,['receive','accept'],true)) throw new RuntimeException('Fixture mode');
$raw=stream_get_contents(STDIN,262145);
$key=getenv('BAKATA_MARKET_FIXTURE_KEY_HEX');
if (!is_string($key)||!preg_match('/\A[a-f0-9]{64}\z/D',$key)||!is_string($raw)||strlen($raw)>262144)
    throw new RuntimeException('Fixture input');
$verified=\Bakata\Core\Intelligence\ObservedMarketReturn::verify($raw,hex2bin($key),$now);
$id=$verified['binding']['request_id'];
if ($mode==='accept') {
    echo json_encode($receipt::accept($raw,hex2bin($key),$now),JSON_THROW_ON_ERROR);
    return;
}
if ($receipt::inspect($id,$now)!==null||$receipt::accept($raw,hex2bin($key),$now)!=='saved'
    ||$receipt::accept($raw,hex2bin($key),$now)!=='replay') throw new RuntimeException('Fixture acceptance');
$read=$receipt::inspect($id,$now);
if ($read['state']!=='current-fixture'||$read['evidence']['slots'][0]['state']!=='ok'
    ||$read['evidence']['slots'][0]['returned']!==0||$read['evidence']['slots'][0]['references']!==[]
    ||$read['commercial_authorized']!==false||$read['first_envelope_payload_sha256']!==$verified['payload_sha256'])
    throw new RuntimeException('Fixture readback');
echo "Python signed exact WordPress snapshot and durable PHP receipt PASS\n";
