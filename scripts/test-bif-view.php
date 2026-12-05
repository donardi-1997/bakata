<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/FunnelPublishedView.php';
use Bakata\Core\Intelligence\FunnelPublishedView as View;
function check(bool $ok): void { if (!$ok) throw new RuntimeException('BIF contract failed'); }
$raw=stream_get_contents(STDIN); $input=json_decode($raw,true,32,JSON_THROW_ON_ERROR);
$now=$input['published_at']; $d=View::decode($raw,$now);
check($d['counts']['shortlisted']===1 && $d['rows'][0]['price_minor']===null);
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
    $bad=$input; $mutate($bad['rows'][0]);
    try { View::decode(json_encode($bad),$now); throw new RuntimeException('Evidence mutation accepted'); }
    catch (InvalidArgumentException $e) {}
}
try { View::decode($raw,$now+901); throw new RuntimeException('Stale accepted'); }
catch (OutOfRangeException $e) {}
$path=tempnam(sys_get_temp_dir(),'bif-test-');
try {
    file_put_contents($path,$raw); chmod($path,0640); touch($path,$now);
    check(View::read($path,$now)['status']==='fresh');
    check(View::read($path,$now+901)['status']==='stale');
    chmod($path,0666); check(View::read($path,$now)['status']==='invalid');
} finally { unlink($path); }
echo "BIF projection contract OK\n";
