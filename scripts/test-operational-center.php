<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CommercialCenterSnapshot.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/OperationalCenterSnapshot.php';
use Bakata\Core\Intelligence\OperationalCenterSnapshot as S;
function ck(bool $v): void { if (!$v) throw new RuntimeException('Operational center assertion failed.'); }
function reject(array $d): void {
    try { S::decode(json_encode($d,JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES)); }
    catch (InvalidArgumentException|JsonException $e) { return; }
    throw new RuntimeException('Invalid operational center accepted.');
}
$d=S::decode(stream_get_contents(STDIN,S::MAX_BYTES+1));
ck($d['rows'][0]['state']==='testing'&&$d['rows'][0]['submitted']===1);
ck($d['budget']['reserved_spend_minor']==='16000000');
ck(count(S::filter($d['rows'],'testing','fixture'))===1&&S::filter($d['rows'],'discarded','')===[]);
$bad=$d; $bad['spend_authorized']=true; reject($bad);
$bad=$d; $bad['budget']['available_spend_minor']='1'; reject($bad);
$bad=$d; $bad['rows'][0]['experiments'][0]['reservation']['reserved_spend_minor']='1'; reject($bad);
$bad=$d; $bad['rows'][0]['approval_current']=true; reject($bad);
$bad=$d; $bad['rows'][0]['flags'][]='<script>'; reject($bad);
$bad=$d; $bad['rows'][0]['submitted']=0; reject($bad);
$bad=$d; $bad['rows'][0]['experiments'][0]['customer']='secret'; reject($bad);
$bad=$d; $bad['rows'][]=$d['rows'][0]; reject($bad);
echo "Operational center export contract passed.\n";
