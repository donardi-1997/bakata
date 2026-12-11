<?php
declare(strict_types=1);
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Commerce/DropifyDraftImport.php';
use Bakata\Core\Commerce\DropifyDraftImport as I;
function sanitize_text_field($s){return trim(strip_tags($s));}
function sanitize_title($s){return strtolower(trim($s));}
function wc_format_decimal($n){return number_format((float)$n,2,'.','');}
class P {
    function __construct(private int $id,private string $sku,private string $type,private array $meta,private int $parent=0,private array $attrs=[],private string $status='private',private bool $buy=false){}
    function get_id(){return $this->id;}
    function get_sku(){return $this->sku;}
    function is_type($t){return $this->type===$t;}
    function get_meta($k,$single=true){return $this->meta[$k]??'';}
    function get_parent_id(){return $this->parent;}
    function get_attributes($ctx='view'){return $this->attrs;}
    function get_status(){return $this->status;}
    function is_purchasable(){return $this->buy;}
}
function ck($ok,$label){if(!$ok)throw new RuntimeException($label);}
$meta=['_bakata_dropi_source_id'=>'99','_bakata_dropi_store_id'=>'2'];
$p=new P(21,'HM-03','simple',$meta);
$at='2026-12-11T14:45:00+00:00';
$s=I::observationSnapshot((object)['id'=>99,'sku'=>'HM-03','type'=>'SIMPLE','sale_price'=>28000,'stock'=>0],$p,[],$at);
ck($s['rows'][21]['observed_price']==='28000.00'&&$s['rows'][21]['observed_stock']==='0','simple');
$v=new P(26,'bed','variable',$meta);
$c=new P(27,'bed-1','variation',['_bakata_dropi_variation_id'=>'7'],26,['opcion'=>'Beige pequeña']);
$variant=(object)['id'=>7,'sku'=>'bed-1','attribute_values'=>[(object)['value'=>'Beige pequeña']],'warehouse_product_variation'=>[(object)['stock'=>13]],'sale_price'=>35000];
$source=(object)['id'=>99,'sku'=>'bed','type'=>'VARIABLE','variations'=>[$variant]];
$s=I::observationSnapshot($source,$v,[$c],$at);
ck(count($s['rows'])===2&&$s['rows'][26]['observed_stock_basis']==='variant_only'&&$s['rows'][27]['observed_stock']==='13'&&$s['rows'][27]['observed_price']==='35000.00','variable');
unset($variant->sale_price);$s=I::observationSnapshot($source,$v,[$c],$at);
ck($s['rows'][27]['observed_price']==='','no parent fallback');
$cases=[
 [(object)['id'=>98,'sku'=>'bed','type'=>'VARIABLE','variations'=>[$variant]],[$c]],
 [(object)['id'=>99,'sku'=>'wrong','type'=>'VARIABLE','variations'=>[$variant]],[$c]],
 [(object)['id'=>99,'sku'=>'bed','type'=>'SIMPLE','variations'=>[$variant]],[$c]],
 [(object)['id'=>99,'sku'=>'bed','type'=>'VARIABLE','variations'=>[]],[$c]],
 [(object)['id'=>99,'sku'=>'bed','type'=>'VARIABLE','variations'=>[$variant,$variant]],[$c]],
 [$source,[$c,$c]],
 [$source,[]],
 [$source,[new P(27,'wrong','variation',['_bakata_dropi_variation_id'=>'7'],26,['opcion'=>'Beige pequeña'])]],
 [$source,[new P(27,'bed-1','variation',['_bakata_dropi_variation_id'=>'7'],26,['opcion'=>'Azul grande'])]],
 [$source,[new P(27,'bed-1','variation',['_bakata_dropi_variation_id'=>'7'],99,['opcion'=>'Beige pequeña'])]],
 [$source,[new P(27,'bed-1','variation',['_bakata_dropi_variation_id'=>'7'],26,['opcion'=>'Beige pequeña'],'publish')]],
];
foreach($cases as [$input,$children]){
 $failed=false;try{I::observationSnapshot($input,$v,$children,$at);}catch(RuntimeException $e){$failed=true;}
 ck($failed,'must reject mismatch');
}
$axes=new P(27,'bed-1','variation',['_bakata_dropi_variation_id'=>'7'],26,['color'=>'Rojo','talla'=>'S']);
$variant->attribute_values=[(object)['attribute_name'=>'Color','value'=>'Rojo'],(object)['attribute_name'=>'Talla','value'=>'S']];
ck(I::observationSnapshot($source,$v,[$axes],$at)['rows'][27]['sku']==='bed-1','named axes');
$variant->attribute_values=[(object)['attribute_name'=>'Color','value'=>'S'],(object)['attribute_name'=>'Talla','value'=>'Rojo']];
$failed=false;try{I::observationSnapshot($source,$v,[$axes],$at);}catch(RuntimeException $e){$failed=true;}
ck($failed,'swapped axes rejected');
echo "DRAFT_REFRESH_SNAPSHOT_PASS ".(count($cases)+5).PHP_EOL;
