<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/FunnelPublishedView.php';
use Bakata\Core\Intelligence\FunnelPublishedView as View;
function check(bool $ok): void { if (!$ok) throw new RuntimeException('BIF contract failed'); }
$raw=stream_get_contents(STDIN); $input=json_decode($raw,true,32,JSON_THROW_ON_ERROR);
$now=$input['published_at']; $d=View::decode($raw,$now);
check($d['counts']['shortlisted']===1 && $d['rows'][0]['price_minor']===null);
check($d['schema']==='bakata-bif-view-v2'&&$d['rows'][0]['screening']['status']==='insufficient-evidence');
check($d['rows'][0]['screening']['rubric_version']==='int06-v1'&&$d['rows'][0]['screening']['score_bps']===null);
$screeningBasic=$input;
$screeningBasic['rows'][0]=array_intersect_key($input['rows'][0],array_flip([
    'product_ref','title','market_status','action','blockers','min_price_minor',
    'price_minor','contribution_minor','cpa_minor','roas','screening',
]));
check(View::decode(json_encode($screeningBasic),$now)['schema']==='bakata-bif-view-v2');
$legacy=$input; $legacy['schema']='bakata-bif-view-v1'; unset($legacy['rows'][0]['screening']);
check(View::decode(json_encode($legacy),$now)['schema']==='bakata-bif-view-v1');
$legacyBasic=$legacy;
$legacyBasic['rows'][0]=array_intersect_key($legacy['rows'][0],array_flip([
    'product_ref','title','market_status','action','blockers','min_price_minor',
    'price_minor','contribution_minor','cpa_minor','roas',
]));
check(View::decode(json_encode($legacyBasic),$now)['schema']==='bakata-bif-view-v1');
$bad=$legacyBasic; $bad['rows'][0]['unexpected']=true;
try { View::decode(json_encode($bad),$now); throw new RuntimeException('Extra field accepted'); }
catch (InvalidArgumentException $e) {}
$bad=$input; $bad['rows'][0]['screening']['score_bps']=9000;
try { View::decode(json_encode($bad),$now); throw new RuntimeException('Invented score accepted'); }
catch (InvalidArgumentException $e) {}
$bad=$input; $bad['rows'][0]['screening']['eligible_for_test']=true;
try { View::decode(json_encode($bad),$now); throw new RuntimeException('Eligibility mutation accepted'); }
catch (InvalidArgumentException $e) {}
foreach (['commercial_authorized'=>true,'mode'=>'observed','scanned'=>999] as $key=>$value) {
    $bad=$input; $bad[$key]=$value;
    try { View::decode(json_encode($bad),$now); throw new RuntimeException('Mutation accepted'); }
    catch (InvalidArgumentException $e) {}
}
foreach ([
    static function (array &$row): void { $row['research_rank']=0; },
    static function (array &$row): void { $row['selection_reasons']=['commercial-winner']; },
    static function (array &$row): void { $row['page_sha256']='not-a-digest'; },
    static function (array &$row): void { $row['stock_reported']=0; },
    static function (array &$row): void { $row['observed_at']=$row['observed_at']+1; },
] as $mutate) {
    $bad=$input; unset($bad['rows'][0]['screening']); $bad['schema']='bakata-bif-view-v1'; $mutate($bad['rows'][0]);
    try { View::decode(json_encode($bad),$now); throw new RuntimeException('Evidence mutation accepted'); }
    catch (InvalidArgumentException $e) {}
}
try { View::decode($raw,$now+901); throw new RuntimeException('Stale accepted'); }
catch (OutOfRangeException $e) {}
$path=tempnam(sys_get_temp_dir(),'bif-test-');
try {
    file_put_contents($path,$raw); chmod($path,0640); touch($path,$now);
    check(View::read($path,$now)===['status'=>'fresh','data'=>$d]);
    check(View::read($path,$now+901)===['status'=>'stale','data'=>null]);
    touch($path,$now+901);
    check(View::read($path,$now+901)===['status'=>'stale','data'=>null]);
    touch($path,$now);
    chmod($path,0666); check(View::read($path,$now)['status']==='invalid');
} finally { unlink($path); }
echo "BIF projection contract OK\n";
