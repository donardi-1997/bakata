<?php
declare(strict_types=1);
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Commerce/DropifyDraftCategories.php';
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Commerce/DropifyDraftImport.php';
use Bakata\Core\Commerce\DropifyDraftCategories as C;
use Bakata\Core\Commerce\DropifyDraftImport as I;
function sanitize_text_field($x){return trim(strip_tags($x));}
function sanitize_title($x){return strtolower(str_replace(' ','-',trim($x)));}
function get_option($key,$default=0){return 15;}
function current_user_can($cap){return $GLOBALS['allow'];}
class WP_Term {public function __construct(public int $term_id,public string $name){}}
function get_term_by($field,$value,$tax){return $GLOBALS['terms'][$value]??false;}
function get_term($id,$tax){foreach($GLOBALS['terms'] as $term){if($term->term_id===$id)return $term;}return false;}
function wp_insert_term($name,$tax){$GLOBALS['created']++;$GLOBALS['terms'][$name]=new WP_Term(100,$name);return ['term_id'=>100];}
function is_wp_error($value){return false;}
function ck($yes,$msg){if(!$yes)throw new RuntimeException($msg);}
$cases=0;
foreach([
 [['Otro','Hogar','Belleza'],['Hogar'=>new WP_Term(16,'Hogar')],true,[16],0],
 [['Otro','Hogar','Belleza'],[],true,[],0],
 [['Otro','Hogar','Hogar'],[],true,[100],1],
 [['Otro','Otros'],[],true,[],0],
 [['Hogar'],[],false,[],0],
 [['Hogar'],['Hogar'=>new WP_Term(15,'Hogar')],false,[],0],
 [['Hogar','Belleza'],['Hogar'=>new WP_Term(16,'Hogar'),'Belleza'=>new WP_Term(17,'Belleza')],true,[16,17],0],
] as [$labels,$terms,$allow,$expected,$expectedCreated]){
 $created=0;ck(C::resolve($labels)===$expected&&$created===$expectedCreated,'category case');++$cases;
}
class Variant {
 public function __construct(private $parent='21',private $source='7',private $sku='HM-03-R',private $status='private',private $attrs=['color'=>'Rojo'],private $stock='0',private $price='',private $buy=false){}
 public function is_type($type){return $type==='variation';}
 public function get_parent_id($ctx){return $this->parent;}
 public function get_meta($key,$single,$ctx){return $this->source;}
 public function get_sku($ctx){return $this->sku;}
 public function get_status($ctx){return $this->status;}
 public function get_attributes($ctx){return $this->attrs;}
 public function get_stock_quantity($ctx){return $this->stock;}
 public function get_price($ctx){return $this->price;}
 public function is_purchasable(){return $this->buy;}
}
$m=new ReflectionMethod(I::class,'matchesVariation');
foreach([[new Variant(),true],[new Variant(parent:22),false],[new Variant(source:8),false],[new Variant(status:'publish'),false],[new Variant(attrs:['color'=>'Azul']),false],[new Variant(stock:1),false],[new Variant(price:'12'),false],[new Variant(buy:true),false]] as [$v,$expected]){
 ck($m->invoke(null,$v,21,7,'HM-03-R',['color'=>'Rojo'])===$expected,'variation case');++$cases;
}
echo json_encode(['status'=>'PASS','category_and_variation_cases'=>$cases]).PHP_EOL;
