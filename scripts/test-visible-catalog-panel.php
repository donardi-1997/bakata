<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogPanel.php';
use Bakata\Core\Intelligence\VisibleCatalogPanel as Panel;
function ck(bool $ok): void {if(!$ok) throw new RuntimeException('Assertion failed');}
$now=time();
$at=gmdate('Y-m-d\TH:i:s',$now).'.000Z';
$row=['external_id'=>'96','sku'=>'025216','title'=>'Producto á','display_price'=>'7.000','suggested_price'=>'17.000','display_stock'=>'0','category'=>'Otro','warehouse'=>'Bodega','store'=>'Tienda'];
$data=['schema'=>'bakata-dropify-visible-v1','captured_at'=>$at,'rows'=>[$row]];
$decode=static fn($d)=>Panel::decode(json_encode($d,JSON_THROW_ON_ERROR),$now);
$r=$decode($data)[0];
$v=json_decode($r['payload'],true,12,JSON_THROW_ON_ERROR);
ck($v['display_price']===7000 && $v['suggested_price']===17000 && $v['display_stock']===0 && $v['sku']==='025216');
ck($decode($data)===$decode($data));
foreach (['token'=>'secret','display_price'=>'-2','external_id'=>'0','store'=>'','display_stock'=>'10000001'] as $k=>$v) {
 $bad=$data;$bad['rows'][0][$k]=$v;
 try {$decode($bad);throw new RuntimeException('accepted invalid row');} catch(InvalidArgumentException) {}
}
$bad=$data;$bad['rows'][]=$row;
try {$decode($bad);throw new RuntimeException('accepted duplicate');} catch(InvalidArgumentException) {}
$bad=$data;$bad['captured_at']='2099-01-01T00:00:00.000Z';
try {$decode($bad);throw new RuntimeException('accepted future');} catch(InvalidArgumentException) {}
echo "Visible catalog decode PASS\n";

$req=['schema'=>'bakata-catalog-census-request-v1','request_id'=>'catalog-'.str_repeat('a',32),
 'operator_id'=>1,'requested_at'=>$now,'expires_at'=>$now+604800];
ck(Panel::censusRequestValid($req,$now));
ck(!Panel::censusRequestValid($req,$now+604800));
ck(!Panel::censusRequestValid($req,$now-1));
foreach (['operator_id'=>'1','request_id'=>'anything','expires_at'=>$now+604801,'schema'=>'other'] as $k=>$v) {
 $bad=$req;$bad[$k]=$v;ck(!Panel::censusRequestValid($bad,$now));
}
$bad=$req;$bad['command']='docker run';ck(!Panel::censusRequestValid($bad,$now));
echo "Catalog census request validation PASS\n";
