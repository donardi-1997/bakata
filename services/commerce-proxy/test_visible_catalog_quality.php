<?php
declare(strict_types=1);
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogPanel.php';
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogQuality.php';
use Bakata\Core\Intelligence\VisibleCatalogPanel as V;
use Bakata\Core\Intelligence\VisibleCatalogQuality as Q;
$n=1797000000;$checks=0;
function ck($ok,$name){global $checks;if(!$ok)throw new RuntimeException($name);++$checks;}
function row($id,$over=[],$delta=0){
 global $n;
 $v=array_replace(['external_id'=>(string)$id,'sku'=>'S-'.$id,'title'=>'Producto '.$id,'store'=>'bakata.store','category'=>'Hogar','warehouse'=>'Bodega','display_price'=>'35000','suggested_price'=>'70000','display_stock'=>'20'],$over);
 return V::decode(json_encode(['schema'=>'bakata-dropify-visible-v1','captured_at'=>gmdate('Y-m-d\TH:i:s',$n+$delta).'.000Z','rows'=>[$v]],JSON_THROW_ON_ERROR),$n)[0];
}
function fails($fn){try{$fn();}catch(Throwable $e){return true;}return false;}
$r=Q::report([],$n);ck($r['products']===0&&$r['shortlist']===[],'empty');
$r=Q::report([row(1),row(2,['display_stock'=>'']),row(3,['display_stock'=>'0']),row(4,['display_price'=>'']),row(5,['suggested_price'=>'0']),row(6,['display_price'=>'75000']),row(7,[], -86401),row(8,[],1),row(9,['sku'=>'S-1','category'=>'','warehouse'=>''])],$n);
ck($r['products']===9,'population');
ck(array_sum($r['states'])===9&&$r['states']===['eligible'=>2,'needs_evidence'=>5,'below_filter'=>2],'partition');
ck($r['quality']['stock_unknown']===1&&$r['quality']['stock_zero']===1&&$r['quality']['stock_positive']===7,'stock');
ck($r['quality']['price_missing']===1&&$r['quality']['suggested_zero']===1&&$r['quality']['suggested_below_price']===1,'prices');
ck($r['quality']['stale']===1&&$r['quality']['future']===1,'freshness');
ck($r['quality']['duplicate_sku_products']===2&&$r['quality']['category_missing']===1&&$r['quality']['warehouse_missing']===1,'quality');
ck(!$r['coverage_verified']&&!$r['commercial_authorized'],'no approval');
$r=Q::report([row(1,['display_price'=>'10000']),row(2,['display_price'=>'10000','display_stock'=>'21']),row(3,['display_price'=>'20000'])],$n);
ck(array_column($r['shortlist'],'external_id')===['2','1','3'],'ordering');
$r=Q::report([row(1,['suggested_price'=>'60000','display_price'=>'30000']),row(2,['suggested_price'=>'150000','display_price'=>'120000']),row(3,['suggested_price'=>'59999','display_price'=>'10000']),row(4,['suggested_price'=>'150001','display_price'=>'10000'])],$n);
ck($r['states']['eligible']===2&&$r['states']['below_filter']===2,'boundaries');
$x=row(1);ck(fails(fn()=>Q::report([$x,$x],$n)),'duplicate identity');
$bad=$x;$bad['digest']=str_repeat('a',64);ck(fails(fn()=>Q::report([$bad],$n)),'digest');
$bad=$x;$bad['identity']=str_repeat('a',64);ck(fails(fn()=>Q::report([$bad],$n)),'identity');
$generator=static function(){for($i=1;$i<=10000;$i++)yield row($i);};
$r=Q::report($generator(),$n);ck($r['products']===10000&&$r['states']['eligible']===10000&&count($r['shortlist'])===50,'scale');
$overflow=static function(){for($i=1;$i<=10001;$i++)yield row($i);};
ck(fails(fn()=>Q::report($overflow(),$n)),'scope cap');
echo "VISIBLE_CATALOG_QUALITY_PASS $checks\n";
