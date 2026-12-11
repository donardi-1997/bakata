<?php
declare(strict_types=1);
require dirname(__DIR__).'/wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogExport.php';
use Bakata\Core\Intelligence\VisibleCatalogExport as E;
$now=strtotime('2026-12-11T18:00:00Z');$n=0;
function ck($v,$m){global $n;if(!$v)throw new RuntimeException($m);++$n;}
function fixture($i){
    $p=['external_id'=>(string)$i,'sku'=>'','title'=>'Bomba de vacío portátil','display_price'=>35000,'suggested_price'=>70000,'display_stock'=>null,'category'=>'Hogar','warehouse'=>'','store'=>'bakata.store'];
    $raw=json_encode($p,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE);
    return ['identity'=>hash('sha256',json_encode([$p['store'],$p['external_id']],JSON_THROW_ON_ERROR)),'observed_at'=>'2026-12-11T17:00:00.000Z','digest'=>hash('sha256',$raw),'payload'=>$raw,'operator_id'=>12345];
}
$a=fixture(1);$b=fixture(2);
$encoded=E::encode([$a,$b],$now);
if(($argv[1]??'')==='fixture'){echo $encoded;exit;}
$d=json_decode($encoded,true,12,JSON_THROW_ON_ERROR);
ck(count($d['rows'])===2&&$d['rows'][0]['payload']===$a['payload'],'payload preservation');
ck(!isset($d['rows'][0]['operator_id'])&&!$d['commercial_authorized'],'minimized envelope');
ck(json_decode(E::encode([],$now),true)['rows']===[],'empty');
foreach ([[$a,$a],[array_replace($a,['digest'=>str_repeat('0',64)])],[array_replace($a,['observed_at'=>'2026-02-31T00:00:00.000Z'])]] as $bad) {
    try{E::encode($bad,$now);throw new RuntimeException('Accepted invalid');}catch(InvalidArgumentException){ck(true,'rejected');}
}
$rows=static function($n){for($i=1;$i<=$n;++$i)yield fixture($i);};
ck(count(json_decode(E::encode($rows(10000),$now),true,12,JSON_THROW_ON_ERROR)['rows'])===10000,'scale');
try{E::encode($rows(10001),$now);throw new RuntimeException('Accepted cap');}catch(InvalidArgumentException){ck(true,'cap');}
echo "VISIBLE_CATALOG_EXPORT_PASS $n\n";
