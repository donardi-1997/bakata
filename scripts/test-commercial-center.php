<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CommercialCenterSnapshot.php';
use Bakata\Core\Intelligence\CommercialCenterSnapshot as S;
function ck(bool $v): void { if (!$v) throw new RuntimeException('Commercial center assertion failed.'); }
function reject(array $d): void {
    try { S::decode(json_encode($d,JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES)); }
    catch (InvalidArgumentException|JsonException $e) { return; }
    throw new RuntimeException('Invalid commercial center accepted.');
}
$d=S::decode(stream_get_contents(STDIN,S::MAX_BYTES+1));
ck($d['counts']['scale']===1 && $d['portfolio']['selected_count']===1);
ck($d['rows'][0]['actual_net_minor']==='25000000');
ck(S::money('25000000')==='COP 250.000,00');
ck(S::money('-100000000000000000001')==='COP −1.000.000.000.000.000.000,01');
ck(count(S::filter($d['rows'],'scale','fixture'))===1);
ck(S::filter($d['rows'],'hold','')===[]);
$bad=$d; $bad['spend_authorized']=true; reject($bad);
$bad=$d; $bad['counts']['scale']=0; reject($bad);
$bad=$d; $bad['portfolio']['loss_minor']='1'; reject($bad);
$bad=$d; $bad['rows'][0]['selection_conflict']=true; reject($bad);
$bad=$d; $bad['rows'][0]['flags'][]='<script>'; reject($bad);
$bad=$d; $bad['rows'][0]['actual_net_minor']=25000000; reject($bad);
$bad=$d; $bad['rows'][0]['unknown']='secret'; reject($bad);
echo "Commercial center export contract passed.\n";
