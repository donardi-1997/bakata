<?php
declare(strict_types=1);
define('ABSPATH','/fixture/');
function add_action(...$a){}
require dirname(__DIR__,2).'/infra/commerce-proxy/mu-plugins/bakata-session-catalog-pilot.php';
function ck($x,$m){if(!$x)throw new RuntimeException($m);}
function item($id,$type='SIMPLE') {return (object)['id'=>$id,'name'=>'Producto '.$id,'sku'=>'X','type'=>$type,'sale_price'=>'10000','suggested_price'=>'20000','stock'=>0,'store'=>(object)['id'=>2,'store'=>'bakata.store','token'=>'synthetic-secret'],'user'=>(object)['name'=>'Bodega','plan'=>(object)['dropi_percent_product_supplier'=>'10','dropi_product_supplier_increment_fixed'=>false]],'categories'=>[(object)['name'=>'Hogar']]];}
$p=item(96);$q=item(99,'VARIABLE');$r=BakataSessionCatalogPilot::project([$p,$q],null);
ck($r['ids']===['96','99']&&$r['last']==='99','ids');
ck($r['rows'][0]['display_price']==='11000','price semantics');
ck($r['rows'][0]['display_stock']==='0'&&$r['rows'][1]['display_stock']==='','unknown vs zero');
ck(!str_contains(json_encode($r),'synthetic-secret'),'no secret');
$p->warehouse_product=[(object)['stock'=>3],(object)['stock'=>4]];
ck(BakataSessionCatalogPilot::project([$p],null)['rows'][0]['display_stock']==='7','warehouse sum');
$p->warehouse_product[]=(object)[];
ck(BakataSessionCatalogPilot::project([$p],null)['rows'][0]['display_stock']==='','invalid warehouse unknown');
unset($p->user->plan);
ck(BakataSessionCatalogPilot::project([$p],null)['rows'][0]['display_price']==='','unknown price');
foreach([[[$q,$p],null],[[$p],'96'],[[item(1),item(1)],null],[array_map('item',range(1,11)),null]] as [$items,$last]){
 $failed=false;try{BakataSessionCatalogPilot::project($items,$last);}catch(RuntimeException $e){$failed=true;}ck($failed,'reject order/size');
}
$p->store->id=3;$failed=false;try{BakataSessionCatalogPilot::project([$p],null);}catch(RuntimeException $e){$failed=true;}ck($failed,'store');
ck(BakataSessionCatalogPilot::project([],'99')['last']==='99','empty');
echo "SESSION_CATALOG_PROJECTION_PASS 13\n";
