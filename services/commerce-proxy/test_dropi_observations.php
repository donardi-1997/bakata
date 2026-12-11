<?php
declare(strict_types=1);
define('ABSPATH','/synthetic/');
function add_action(...$args){}
function current_user_can($cap,...$args){return $GLOBALS['allowed'] && ($cap==='manage_woocommerce'||$cap==='edit_post');}
function wc_get_product($id){return $GLOBALS['products'][$id]??false;}
function get_option($key,$default=null){return $GLOBALS['receipt'];}
function esc_html($value){return htmlspecialchars((string)$value,ENT_QUOTES,'UTF-8');}
require dirname(__DIR__,2).'/infra/commerce-proxy/mu-plugins/bakata-dropi-observations.php';
class Product {
    function __construct(private int $id,private string $type,private array $meta,private string $sku,private array $children=[],private int $parent=0){}
    function is_type($type){return in_array($this->type,(array)$type,true);}
    function get_id(){return $this->id;}
    function get_sku(){return $this->sku;}
    function get_children(){return $this->children;}
    function get_parent_id(){return $this->parent;}
    function get_attributes(){return ['opcion'=>'<script>Rojo</script>'];}
    function get_meta($key,$single=true){return $this->meta[$key]??'';}
}
function ck($ok,$label){if(!$ok)throw new RuntimeException($label);}
$allowed=true;
$receipt=['state'=>'succeeded','product_id'=>26,'source_id'=>314656,'store_id'=>2];
$parent=new Product(26,'variable',['_bakata_dropi_source_id'=>'314656','_bakata_dropi_store_id'=>'2','_bakata_dropi_observed_price'=>'35000.00','_bakata_dropi_observed_stock_basis'=>'variant_only'],'parent',[27,28]);
$variant=new Product(27,'variation',['_bakata_dropi_variation_id'=>'99','_bakata_dropi_observed_stock'=>'0','_bakata_dropi_observed_stock_basis'=>'warehouse_sum','_bakata_dropi_suggested_price'=>'70000'],'child',[],26);
$wrong=new Product(28,'variation',['_bakata_dropi_variation_id'=>'98'],'wrong-parent',[],99);
$products=[26=>$parent,27=>$variant,28=>$wrong];
ck(bakata_dropi_observation_product(26)===$parent,'authorized');
ck(bakata_dropi_observation_row($variant)===['Sin dato','70000','0','Por bodegas','Sin dato'],'unknown distinct from zero');
ck(bakata_dropi_observation_row($parent)===['35000.00','Sin dato','Sin dato','Por variante','Sin dato'],'parent');
ob_start();bakata_dropi_render_observations((object)['ID'=>26]);$html=ob_get_clean();
ck(str_contains($html,'70000')&&str_contains($html,'Sin dato'),'render');
ck(str_contains($html,'&lt;script&gt;Rojo')&&!str_contains($html,'<script>'),'escaped');
ck(!str_contains($html,'wrong-parent'),'wrong parent');
$allowed=false;ck(bakata_dropi_observation_product(26)===null,'denied');
$allowed=true;$receipt['state']='pending';ck(bakata_dropi_observation_product(26)===null,'pending');
$receipt['state']='succeeded';$receipt['store_id']=3;ck(bakata_dropi_observation_product(26)===null,'mismatch');
echo "DROPI_OBSERVATIONS_PASS 9\n";
$now=(new DateTimeImmutable('2026-12-11T15:00:00+00:00'))->getTimestamp();
$cases=[
 ['2026-12-11T15:00:00+00:00','Consulta reciente (menos de 30 min)'],
 ['2026-12-11T14:30:01+00:00','Consulta reciente (menos de 30 min)'],
 ['2026-12-11T14:30:00+00:00','Desactualizado (30 min o más)'],
 ['2026-12-10T15:00:00+00:00','Desactualizado (30 min o más)'],
 ['2026-12-11T15:00:01+00:00','Fecha inválida'],
 ['2026-02-30T15:00:00+00:00','Fecha desconocida'],
 ['Sin dato','Fecha desconocida'],
 ['','Fecha desconocida'],
 ['2026-12-11T15:00:00-05:00','Fecha desconocida'],
];
foreach($cases as [$at,$expected])ck(bakata_dropi_observation_freshness($at,$now)===$expected,'freshness '.$at);
ck(str_contains($html,'Antigüedad')&&str_contains($html,'Fecha desconocida'),'freshness rendered');
echo "DROPI_FRESHNESS_PASS ".(count($cases)+1).PHP_EOL;
