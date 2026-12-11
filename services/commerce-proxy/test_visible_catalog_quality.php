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
ck($r['quality']['price_missing']===1&&$r['quality']['suggested_zero']===1&&$r['quality']['suggested_below_price']===2,'prices');
ck($r['quality']['stale']===1&&$r['quality']['future']===1,'freshness');
ck($r['quality']['duplicate_sku_products']===2&&$r['quality']['category_missing']===1&&$r['quality']['warehouse_missing']===1,'quality');
ck(!$r['coverage_verified']&&!$r['commercial_authorized'],'no approval');
$r=Q::report([row(1,['display_stock'=>'0'],-86401),row(2,['suggested_price'=>'150001'],1),row(3,['display_stock'=>'0']),row(4)],$n);
ck($r['states']===['eligible'=>1,'needs_evidence'=>2,'below_filter'=>1],'freshness precedes commercial filters');
ck($r['reasons']['stock_below_min']===2&&$r['reasons']['suggested_outside_range']===1,'historical reasons retained');
ck(array_column($r['shortlist'],'external_id')===['4'],'stale and future excluded from shortlist');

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
$r=Q::report([row(1,['category'=>'Hogar, Camping','warehouse'=>'Bodega A']),row(2,['category'=>'Hogar, Camping','warehouse'=>'Bodega A','display_stock'=>'']),row(3,['category'=>'','warehouse'=>'','display_stock'=>'0']),row(4,['category'=>'7','warehouse'=>'Bodega B','suggested_price'=>'150001'])],$n);
$d=$r['dashboard'];
ck($d['categories']['distinct']===2&&$d['categories']['top'][0]['label']==='Hogar, Camping','exact category combination');
ck($d['categories']['top'][0]['products']===2&&$d['categories']['top'][0]['eligible']===1&&$d['categories']['top'][0]['needs_evidence']===1,'group states');
ck($d['categories']['missing']['products']===1&&$d['warehouses']['missing']['below_filter']===1,'missing retained');
ck($d['categories']['top'][1]['label']==='7','numeric label');
ck(array_sum($d['suggested_price_bands'])===4&&$d['suggested_price_bands']['60000_to_99999']===3&&$d['suggested_price_bands']['over_150000']===1,'price bands');
$many=[];for($i=1;$i<=14;$i++)$many[]=row($i,['category'=>'C'.$i,'warehouse'=>'W'.$i]);
$many[]=row(15,['category'=>'','warehouse'=>'']);
$r=Q::report($many,$n);
foreach(['categories','warehouses'] as $key){
 $g=$r['dashboard'][$key];ck(count($g['top'])===10&&$g['other']['products']===4&&$g['missing']['products']===1,'bounded groups');
 foreach(['products','eligible','needs_evidence','below_filter','stock_unknown','stock_positive'] as $field)
  ck(array_sum(array_column($g['top'],$field))+$g['other'][$field]+$g['missing'][$field]===($field==='products'||$field==='eligible'||$field==='stock_positive'?15:0),'group reconciliation');
}
$r=Q::report([row(1,['suggested_price'=>'']),row(2,['suggested_price'=>'0']),row(3,['suggested_price'=>'59999']),row(4,['suggested_price'=>'60000']),row(5,['suggested_price'=>'99999']),row(6,['suggested_price'=>'100000']),row(7,['suggested_price'=>'150000']),row(8,['suggested_price'=>'150001'])],$n);
ck(array_values($r['dashboard']['suggested_price_bands'])===[1,1,1,2,2,1],'price boundary partition');
echo "VISIBLE_CATALOG_QUALITY_PASS $checks\n";
