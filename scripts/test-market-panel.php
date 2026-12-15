<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence {
    final class AdminPanel { public const CAPABILITY='manage_options'; public const SLUG='bakata-intelligence'; }
}
namespace {
use Bakata\Core\Intelligence\MarketPanel as Panel;
use Bakata\Core\Intelligence\MarketPublishedView as View;
use Bakata\Core\Intelligence\MarketSnapshot as Snapshot;
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/AdminCharts.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/MarketSnapshot.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/MarketPublishedView.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/MarketPanel.php';

function current_user_can(string $c): bool { return $GLOBALS['bk_can']??true; }
function wp_die(string $m='',string $t='',array $a=[]): never { throw new RuntimeException('die:'.($a['response']??0)); }
function esc_html(string $v): string { return htmlspecialchars($v,ENT_QUOTES|ENT_SUBSTITUTE,'UTF-8'); }
function esc_url(string $v): string { return str_starts_with($v,'https://')?htmlspecialchars($v,ENT_QUOTES,'UTF-8'):''; }
function admin_url(string $p=''): string { return 'https://example.test/wp-admin/'.$p; }
function check(bool $ok,string $label): void { if (!$ok) { throw new RuntimeException('Market panel assertion failed: '.$label); } }
function reject(array $d,string $label): void {
    try { Snapshot::decode(json_encode($d,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES)); }
    catch (InvalidArgumentException|JsonException|ValueError $e) { return; }
    throw new RuntimeException('Invalid projection accepted: '.$label);
}

$raw=stream_get_contents(STDIN,Snapshot::MAX_BYTES+1);
$d=Snapshot::decode($raw);
$byId=array_column($d['candidates'],null,'id');
check($byId['BK-CAND-901']['market']['median']===4850000,'median from two listings');
check($byId['BK-CAND-901']['margin_pct']===null && $byId['BK-CAND-901']['missing_inputs']!==[],'no costs, no margin');
check($byId['BK-CAND-902']['missing_inputs']===[] && $byId['BK-CAND-902']['margin_pct']!==null,'costs produce margin');
check($byId['BK-CAND-903']['status']==='no_evidence','unrelated candidate has no evidence');
check($byId['BK-CAND-901']['dropi_status']==='fresh' && $byId['BK-CAND-901']['dropi_base_price_minor']===1500000
    && $byId['BK-CAND-901']['market_to_base_ratio']==='3.23','fresh Dropi facts and ratio');
check($byId['BK-CAND-902']['dropi_status']==='stale' && $byId['BK-CAND-902']['dropi_base_price_minor']===null
    && $byId['BK-CAND-902']['market_to_base_ratio']===null,'stale Dropi data not shown');
check(array_column(Panel::filterCandidates($d['candidates'],['bk_q'=>'bk-cand-901']),'id')===['BK-CAND-901'],'case-insensitive ID search');
check(array_column(Panel::filterCandidates($d['candidates'],['bk_market_status'=>'no_evidence']),'id')===['BK-CAND-903'],'status filter');
check(array_column(Panel::filterCandidates($d['candidates'],['bk_availability'=>'unknown']),'id')===array_values(array_column(array_filter($d['candidates'],static fn($c)=>$c['dropi_status']!=='fresh'||$c['dropi_stock']===null),'id')),'stale stock unknown');
check(Panel::filterCandidates($d['candidates'],['bk_q'=>'no-such-candidate'])===[],'empty filter');
check(Panel::filterCandidates($d['candidates'],['bk_q'=>['bad'],'bk_competition'=>'invalid','bk_availability'=>'invalid','bk_market_status'=>'invalid'])===$d['candidates'],'invalid filters ignored');
check(Panel::filters(['bk_q'=>str_repeat('x',481)])['bk_q']==='','bounded search');
$staleIdx=array_search('BK-CAND-902',array_column($d['candidates'],'id'),true);
$bad=$d; $bad['candidates'][$staleIdx]['dropi_base_price_minor']=900000; reject($bad,'stale Dropi price shown');
$bad=$d; $bad['candidates'][$staleIdx]['dropi_status']='trusted'; reject($bad,'dropi status enum');

$bad=$d; $bad['approval_granted']=true; reject($bad,'approval');
$noCosts=array_search('BK-CAND-901',array_column($d['candidates'],'id'),true);
check(is_int($noCosts),'fixture candidate without costs present');
$bad=$d; $bad['candidates'][$noCosts]['margin_pct']='99.00'; reject($bad,'margin without costs');
check($d['candidates'][0]['id']==='BK-CAND-902','ranked: evaluable candidate first');
$bad=$d; $bad['candidates'][0]['listings'][0]['url']='javascript:alert(1)'; reject($bad,'url scheme');
$bad=$d; $bad['candidates'][0]['listings'][0]['url']='http://shop.example.co/x'; reject($bad,'http url');
$bad=$d; $bad['candidates'][0]['status']='buy_now'; reject($bad,'status enum');
$bad=$d; $bad['candidates'][0]['market']['min']=99999999; reject($bad,'min above median');
$bad=$d; $bad['candidates'][0]['token']='x'; reject($bad,'extra key');

foreach ([64,70,128] as $length) {
    $fixture=$d;
    $fixture['candidates'][$noCosts]['dropi_approval_ref']=str_repeat('a',$length);
    $decodedRef=Snapshot::decode(json_encode($fixture,JSON_THROW_ON_ERROR));
    check($decodedRef['candidates'][$noCosts]['dropi_approval_ref']===str_repeat('a',$length),'exact approval reference');
}
foreach (['',str_repeat('a',129),'a/b','a b',"a\n",'é',true] as $invalid) {
    $bad=$d; $bad['candidates'][$noCosts]['dropi_approval_ref']=$invalid; reject($bad,'invalid approval reference');
}
$bad=$d; $bad['candidates'][$noCosts]['id']=str_repeat('a',65); reject($bad,'candidate ID bound unchanged');

$extended=$d;
$extended['acquisition']=['blocked'=>1,'budgeted_opener_attempts'=>null,'changed'=>1,
    'coverage_verified'=>false,'elapsed_ms'=>1500,'first_observed'=>1,'http_error'=>0,
    'logical_gets'=>3,'model_calls'=>0,'ok'=>2,'operations'=>3,'other'=>0,
    'unchanged'=>2,'unique_observed'=>4,'unparseable'=>0];
ksort($extended);
$decoded=Snapshot::decode(json_encode($extended,JSON_THROW_ON_ERROR));
check($decoded['acquisition']['unique_observed']===4,'optional acquisition counters');
$bad=$extended; $bad['acquisition']['unique_observed']=5; reject($bad,'acquisition inconsistent totals');
$bad=$extended; $bad['acquisition']['model_calls']=1; reject($bad,'acquisition inference scope');
$bad=$extended; $bad['acquisition']['coverage_verified']=true; reject($bad,'acquisition coverage claim');
$bad=$extended; $bad['acquisition']['token']='secret'; reject($bad,'acquisition extra key');
$bad=$extended; $bad['acquisition']['elapsed_ms']=-1; reject($bad,'acquisition negative duration');
$method=new ReflectionMethod(Panel::class,'acquisitionCharts');
ob_start(); $method->invoke(null,$decoded['acquisition']); $acqHtml=ob_get_clean();
check(str_contains($acqHtml,'Adquisición determinista') && str_contains($acqHtml,'Desconocido')
    && str_contains($acqHtml,'No incluye Dropi ni AgentCore'),'acquisition display scope');

$path=tempnam(sys_get_temp_dir(),'bk-market-');
$link=$path.'-l';
try {
    file_put_contents($path,$raw); chmod($path,0640); $now=time(); touch($path,$now);
    check(View::read($path,$now)['status']==='fresh','fresh');
    check(View::read($path,$now+View::MAX_AGE+1)['status']==='stale','stale');
    check(View::read($path,$now-1)['status']==='invalid','future mtime');
    chmod($path,0646); check(View::read($path,$now)['status']==='invalid','world writable'); chmod($path,0640);
    if (function_exists('symlink') && @symlink($path,$link)) { check(View::read($link,$now)['status']==='invalid','symlink'); unlink($link); }
    unlink($path); check(View::read($path,$now)['status']==='missing','missing');
} finally {
    if (is_link($link) || file_exists($link)) { unlink($link); }
    if (file_exists($path)) { unlink($path); }
}

putenv('BAKATA_MARKET_AUTO');
ob_start(); Panel::render(); $html=ob_get_clean();
check(str_contains($html,'Publicación privada no habilitada') && str_contains($html,'No se muestran comparables simulados')
    && str_contains($html,'page=bakata-funnel') && !str_contains($html,'type="file"'),'disabled by default');
putenv('BAKATA_MARKET_AUTO=1');
ob_start(); Panel::render(); $html=ob_get_clean();
check(str_contains($html,'Sin publicación') && !str_contains($html,'<form'),'missing projection, no form');
$GLOBALS['bk_can']=false;
try { Panel::render(); throw new RuntimeException('unauthorised render'); } catch (RuntimeException $e) { check($e->getMessage()==='die:403','403'); }
putenv('BAKATA_MARKET_AUTO');
echo "Market projection contract and panel checks passed.\n";
}
