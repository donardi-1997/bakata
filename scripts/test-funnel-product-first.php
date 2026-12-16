<?php
declare(strict_types=1);
// Standalone presentation checks for the product-first stage-2 funnel.
// No WordPress bootstrap: only the pure helpers and the GET contract run.

function check(bool $ok,string $message=''): void
{
    if (!$ok) throw new RuntimeException($message!==''?$message:'Assertion failed');
}
function esc_html(string $value): string { return htmlspecialchars($value,ENT_QUOTES|ENT_SUBSTITUTE,'UTF-8'); }
function esc_attr(string $value): string { return esc_html($value); }
function esc_url(string $value): string { return $value; }
function sanitize_text_field(string $value): string { return trim(strip_tags($value)); }
function wp_unslash(mixed $value): mixed { return $value; }
function sanitize_key(string $value): string { return strtolower((string)preg_replace('/[^a-z0-9_\-]/i','',$value)); }
function admin_url(string $path=''): string { return 'https://example.test/wp-admin/'.$path; }
function home_url(string $path=''): string { return 'https://example.test'.$path; }
function wp_parse_url(string $url,int $component=-1): mixed { return parse_url($url,$component); }
function add_query_arg(array $args,string $url): string
{
    $parts=parse_url($url);
    $query=[];
    if (isset($parts['query'])) parse_str((string)$parts['query'],$query);
    foreach ($args as $key=>$value) {
        if ($value===null) unset($query[$key]);
        else $query[$key]=$value;
    }
    $base=($parts['scheme']??'https').'://'.($parts['host']??'example.test').($parts['path']??'/');
    return $base.($query?'?'.http_build_query($query):'');
}
function apply_filters(string $tag,mixed $value,mixed ...$args): mixed
{
    if ($tag==='bakata_funnel_product_images') {
        $GLOBALS['bk_filter_calls']=($GLOBALS['bk_filter_calls']??0)+1;
        $GLOBALS['bk_filter_identities']=$args[0]??[];
        return $GLOBALS['bk_fake_images']??[];
    }
    return $value;
}

function current_user_can(string $capability): bool { return true; }
function get_option(string $option,mixed $default=false): mixed { return $GLOBALS['bk_test_options'][$option]??$default; }
function wp_nonce_field(string $action='-1',string $name='_wpnonce'): string
{
    $html='<input type="hidden" name="'.esc_attr($name).'" value="'.esc_attr($action).'">';
    echo $html;
    return $html;
}
function selected(mixed $selected,mixed $current,bool $display=true): string
{
    $result=($selected==$current)?' selected="selected"':'';
    if ($display) { echo $result; return ''; }
    return $result;
}
function submit_button(string $text='',string $type='primary',string $name='submit',bool $wrap=true): string
{
    $html='<input type="submit" name="'.esc_attr($name).'" class="'.esc_attr($type).'" value="'.esc_attr($text).'">';
    echo $html;
    return $html;
}
function esc_textarea(string $value): string { return esc_html($value); }

require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogPanel.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/AdminCharts.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/ObservedMarketEvidence.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CommercialProfitability.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CommercialCostDeclaration.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CommercialStage2Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/FunnelPanel.php';

use Bakata\Core\Intelligence\FunnelPanel;

function priv(string $method): ReflectionMethod
{
    $reflection=new ReflectionMethod(FunnelPanel::class,$method);
    $reflection->setAccessible(true);
    return $reflection;
}

$id1=str_repeat('a',64);
$id2=str_repeat('b',64);
$id3=str_repeat('c',64);
$id4=str_repeat('d',64);

// Monogram: deterministic letters/tone, no remote media, honest fallback.
$monogram=priv('monogram');
$m1=$monogram->invoke(null,'Producto 96',$id1);
$m2=$monogram->invoke(null,'Producto 96',$id1);
check($m1===$m2,'monogram must be deterministic');
check($m1[0]==='P9','two letters from the display name');
check(in_array($m1[1],['primary','accent','success','warning','error','muted'],true),'known tone');
check($monogram->invoke(null,'   ',$id1)[0]==='·','empty name keeps an honest glyph');
$media=priv('productMedia')->invoke(null,'Producto 96',$id1);
check(str_contains($media,'aria-hidden="true"'),'media is decorative');
check(!str_contains($media,'<img')&&!str_contains($media,'http'),'no image and no remote URL');
echo "Monogram determinism and local-only media PASS\n";

// Identity rendering: hostile title/category escaped, missing values honest.
$identity=priv('productIdentity');
$html=$identity->invoke(null,[
    'name'=>'<script>alert("x")</script>',
    'seed'=>$id1,
    'chips'=>[['SKU',null,'SKU sin dato'],['Categoría','"><img src=x onerror=1>','sin dato']],
    'metrics'=>[['Precio sugerido',null,'Pendiente'],['Stock reportado',null,'Desconocido']],
]);
check(!str_contains($html,'<script'),'title must not inject markup');
check(!str_contains($html,'<img'),'category must not inject markup');
check(str_contains($html,'&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;'),'full hostile title stays escaped, not truncated');
check(str_contains($html,'SKU sin dato'),'missing SKU is explicit');
check(str_contains($html,'Pendiente')&&str_contains($html,'Desconocido'),'unknown metrics are labelled');
$empty=$identity->invoke(null,['name'=>'','seed'=>'','chips'=>[],'metrics'=>[]]);
check(str_contains($empty,'Producto sin nombre publicado'),'empty name placeholder');
echo "Identity escaping and honest placeholders PASS\n";

// Scalar formatting: null is never zero; a real zero stays zero.
$scalar=priv('stage2Scalar');
check($scalar->invoke(null,null)==='Pendiente','null is pending');
check($scalar->invoke(null,0)==='0','zero is a real value');
$money=priv('stage2Money');
check($money->invoke(null,null)==='Pendiente','unknown money is pending');
check($money->invoke(null,0)==='COP 0','zero money is not unknown');
echo "Unknown values never collapse to zero PASS\n";

// Operator translations: exhaustive known set, raw unknown, no success word.
$code=priv('operatorCode');
$known=['not_configured','fail','pass','stock_known','stock_unknown','computed','insufficient_cost_data',
    'acquisition_cost_unknown','logistics_outbound_unknown','scenario_refusal_unknown',
    'non_informative_all_components','stage1_ineligible','insufficient_evidence','high_risk_review',
    'incomplete_components','apto','en_observacion','descartado_temporal','missing_data',
    'confirmed_restriction','unverified_risk','category_missing','suggested_price_missing',
    'suggested_not_positive','display_price_missing_or_invalid','no_crossing','above_grid',
    'below_grid','exact','interpolated','scenario_unknown','config_invalid','missing','non_informative'];
foreach (['O1','O2','O3','O4','C1','C2','C3','C4','R2','R3'] as $component) $known[]='missing_component:'.$component;
foreach ($known as $knownCode) {
    $label=$code->invoke(null,$knownCode);
    check(!str_starts_with($label,'Código no reconocido'),'unmapped code: '.$knownCode);
}
$notConfigured=$code->invoke(null,'not_configured');
check($notConfigured==='Umbral sin configurar','not_configured has its own meaning');
check(stripos($notConfigured,'pasa')===false&&stripos($notConfigured,'aprob')===false,'not_configured is never a success');
check($code->invoke(null,'missing_component:O2')==='Componente faltante: O2','argument codes keep their argument');
check($code->invoke(null,'codigo_inventado')==='Código no reconocido (codigo_inventado). No se interpreta.','unknown code stays raw');
echo "Operator translation exhaustiveness and unknown-code honesty PASS\n";

// Gates: real threshold from the manifest, never invented.
$gate=priv('gatePresentation');
$manifest=['gate_config'=>['confidence_floor'=>60.0,'risk_ceiling'=>20.0]];
$g=$gate->invoke(null,'G1','not_configured',$manifest,['C'=>75.0]);
check($g['label']==='Umbral sin configurar'&&stripos($g['label'],'pasa')===false,'not_configured never passes');
$g=$gate->invoke(null,'G1','fail',$manifest,['C'=>null]);
check($g['label']==='No cumple'&&str_contains($g['detail'],'sin dato'),'fail with null confidence says so');
$g=$gate->invoke(null,'G1','fail',$manifest,['C'=>42.5]);
check(str_contains($g['detail'],'bajo el mínimo 60,00'),'fail below floor shows the real floor');
$g=$gate->invoke(null,'G2','pass',$manifest,['R'=>10.0]);
check(str_contains($g['detail'],'≤ techo 20,00'),'G2 pass shows the real ceiling');
$g=$gate->invoke(null,'G0',false,$manifest,[]);
check($g['label']==='No elegible en etapa 1','G0 false is explicit');
$g=$gate->invoke(null,'G1','fail',[],['C'=>null]);
check(str_contains($g['detail'],'umbral: no configurado'),'absent threshold is not invented');
echo "Gate thresholds and null handling PASS\n";

// Comparison validation: 64-hex only, deduplicated, hard max 3.
$compare=priv('compareIdentities');
check($compare->invoke(null,null)===[],'non-array selection is ignored');
check($compare->invoke(null,[$id1,$id1,$id2,$id3,$id4,'bad',123])===[$id1,$id2,$id3],'dedupe and cap at 3');
check($compare->invoke(null,['A'.str_repeat('a',63)])===[],'uppercase hex is invalid');
$_GET=['bk_stage2_compare'=>[$id1,$id2,$id2]];
$params=priv('stage2Params')->invoke(null);
check($params['compare']===[$id1,$id2],'GET selection is validated');
$_GET=[];
echo "Comparison selection validation PASS\n";

// Queue card: payload-free fields only, honest SKU, no media URL, compare state.
$card=priv('stage2Card')->invoke(null,[
    'identity'=>$id1,'external_id'=>'96','store'=>'Tienda','provider_key'=>'Proveedor',
    'category_key'=>str_repeat('e',64),'pareto_layer'=>1,'opportunity'=>55.5,
    'confidence'=>70.0,'risk'=>10.0,
    'gates'=>json_encode(['G0'=>true,'G1'=>'not_configured','G2'=>'pass'],JSON_THROW_ON_ERROR),
    'profitability'=>json_encode(['base'=>['status'=>'insufficient_cost_data']],JSON_THROW_ON_ERROR),
],['layer'=>1,'provider'=>'','cursor'=>'','identity'=>'','compare'=>[$id1]],1);
check(str_contains($card,'<article'),'semantic product card');
check(str_contains($card,'SKU pendiente'),'SKU is honestly pending when absent');
$cardWithSku=priv('stage2Card')->invoke(null,[
    'identity'=>$id1,'external_id'=>'96','store'=>'Tienda','provider_key'=>'Proveedor','sku'=>'SKU-96',
    'category_key'=>str_repeat('e',64),'pareto_layer'=>1,'opportunity'=>55.5,
    'confidence'=>70.0,'risk'=>10.0,
    'gates'=>json_encode(['G0'=>true,'G1'=>'not_configured','G2'=>'pass'],JSON_THROW_ON_ERROR),
    'profitability'=>json_encode(['base'=>['status'=>'insufficient_cost_data']],JSON_THROW_ON_ERROR),
],['layer'=>1,'provider'=>'','cursor'=>'','identity'=>'','compare'=>[]],0);
check(str_contains($cardWithSku,'SKU-96'),'resolved SKU travels in the queue card');
check(str_contains($card,'Umbral sin configurar'),'gate code translated');
check(!str_contains($card,'>Pasa<'),'not_configured is never Pasa');
check(str_contains($card,'checked="checked"'),'selected comparison is preserved');
check(!str_contains($card,'<img')&&!str_contains($card,'src='),'no image resource');
check(str_contains($card,'aria-label="Ver detalle de Producto 96"'),'detail link names the product');
check(str_contains($card,'https://example.test/wp-admin/admin.php'),'links stay local');
echo "Queue card honesty and local links PASS\n";

// Image resolver seam: pending by default, zero queries, one batch per page.
$GLOBALS['wpdb']=new class {
    public function __call(string $name,array $args): never { throw new RuntimeException('query attempted: '.$name); }
};
$GLOBALS['bk_fake_images']=[];
$GLOBALS['bk_filter_calls']=0;
$images=priv('productImages')->invoke(null,[$id1,$id2,$id1,'no-hex']);
check($GLOBALS['bk_filter_calls']===1,'one resolver call for the batch');
check($GLOBALS['bk_filter_identities']===[$id1,$id2],'canonical identities deduplicated');
check(array_keys($images)===[$id1,$id2],'only canonical identities mapped');
foreach ($images as $image) {
    check($image['status']==='pending'&&$image['main']===null&&$image['gallery']===[],'pending without refs');
}
unset($GLOBALS['wpdb']);
echo "Image resolver pending without query PASS\n";

// Pending rendering: monogram fallback, explicit indicator, no fake image.
$html=priv('productIdentity')->invoke(null,['name'=>'Camisa','seed'=>$id1,'images'=>$images,'chips'=>[],'metrics'=>[]]);
check(str_contains($html,'Imagen pendiente'),'pending indicator');
check(str_contains($html,'bk-product-media'),'monogram fallback');
check(!str_contains($html,'<img')&&!str_contains($html,'bk-product-gallery'),'no image or gallery while pending');
echo "Pending image rendering PASS\n";

// Fake v3 resolver: local refs only, deduplicated gallery, lazy gallery, enlarged view.
$GLOBALS['bk_fake_images']=[
    $id1=>['status'=>'available','main'=>'/wp-content/uploads/2026/12/dhe02-main.jpg',
        'gallery'=>['/wp-content/uploads/2026/12/dhe02-1.jpg','/wp-content/uploads/2026/12/dhe02-main.jpg','https://example.test/local.jpg','https://remote.example/x.jpg','/wp-content/uploads/2026/12/dhe02-2.jpg'],
        'alt'=>''],
    $id2=>['status'=>'available','main'=>'https://remote.example/x.jpg','gallery'=>['data:image/png;base64,AAAA','//remote.example/y.jpg'],'alt'=>''],
    $id3=>['status'=>'available','main'=>'/wp-content/uploads/2026/12/../../secret.jpg','gallery'=>[],'alt'=>''],
];
$images=priv('productImages')->invoke(null,[$id1,$id2,$id3]);
check($images[$id1]['status']==='available'&&$images[$id1]['main']==='/wp-content/uploads/2026/12/dhe02-main.jpg','local main accepted');
check($images[$id1]['gallery']===['/wp-content/uploads/2026/12/dhe02-1.jpg','https://example.test/local.jpg','/wp-content/uploads/2026/12/dhe02-2.jpg'],'gallery deduplicated and limited to local refs');
check($images[$id2]['status']==='unavailable'&&$images[$id2]['main']===null&&$images[$id2]['gallery']===[],'remote and data refs rejected');
check($images[$id3]['status']==='unavailable','path traversal rejected');
$html=priv('productIdentity')->invoke(null,['name'=>'Camisa "><script>alert(1)</script>','seed'=>$id1,'images'=>$images,'chips'=>[],'metrics'=>[],'media_size'=>'detail']);
check(substr_count($html,'<img')===5,'main + enlarged + three thumbnails');
check(str_contains($html,'loading="lazy"')&&str_contains($html,'decoding="async"'),'lazy gallery decoding');
check(str_contains($html,'bk-product-gallery')&&str_contains($html,'bk-product-zoom'),'gallery and enlarged view');
check(!str_contains($html,'onerror'),'no onerror');
check(!str_contains($html,'<script'),'alt text escaped');
check(str_contains($html,'&quot;&gt;&lt;script&gt;'),'alt escaped characters');
check(!str_contains($html,'remote.example'),'remote ref never rendered');
echo "Fake v3 image rendering and ref validation PASS\n";

// Batch semantics through the real list: one resolver call, never per row.
$queueRows=[
    ['identity'=>$id1,'external_id'=>'96','store'=>'Tienda','provider_key'=>'Dropi','category_key'=>str_repeat('f',64),'pareto_layer'=>1,'opportunity'=>'55.25','confidence'=>'70.00','risk'=>null,'gates'=>'{}','profitability'=>'{}','evaluated_at'=>time()],
    ['identity'=>$id2,'external_id'=>'97','store'=>'Tienda','provider_key'=>'Dropi','category_key'=>str_repeat('e',64),'pareto_layer'=>1,'opportunity'=>'40.00','confidence'=>'50.00','risk'=>null,'gates'=>'{}','profitability'=>'{}','evaluated_at'=>time()],
];
$store=new \Bakata\Core\Intelligence\CommercialStage2Store(null,['resultRows'=>static fn(): array => $queueRows]);
$params=['layer'=>1,'provider'=>'','cursor'=>'','identity'=>'','compare'=>[],'notice'=>''];
$GLOBALS['bk_fake_images']=[];
$GLOBALS['bk_filter_calls']=0;
ob_start();priv('stage2List')->invoke(null,$store,$params);$list=ob_get_clean();
check($GLOBALS['bk_filter_calls']===1,'one resolver call per page');
check($GLOBALS['bk_filter_identities']===[$id1,$id2],'page batch covers each unique identity once');
check(substr_count($list,'<article')===2,'two cards');
check(substr_count($list,'Imagen pendiente')===2,'pending per card');
check(!str_contains($list,'<img'),'zero img tags today');
$GLOBALS['bk_fake_images']=[$id1=>['status'=>'available','main'=>'/local/main.jpg','gallery'=>['/local/g1.jpg'],'alt'=>'']];
$GLOBALS['bk_filter_calls']=0;
ob_start();priv('stage2List')->invoke(null,$store,$params);$list=ob_get_clean();
check($GLOBALS['bk_filter_calls']===1,'still one resolver call per page');
check(substr_count($list,'<img')===3,'main + enlarged + one thumbnail on the resolved card');
preg_match_all('/<img[^>]+src="([^"]*)"/',$list,$matches);
check($matches[1]!==[]&&array_values(array_filter($matches[1],static fn(string $src): bool => !str_starts_with($src,'/local/')))===[],'only local refs rendered');
$GLOBALS['bk_fake_images']=[];
echo "Stage-2 list batch image semantics PASS\n";

// Return URL: stage-1 and stage-2 filters survive; invalid values do not.
$_GET=[
    'bk_q'=>'camisa','bk_category'=>'Hogar','bk_stage2_layer'=>'4','bk_stage2_provider'=>'Dropi',
    'bk_stage2_cursor'=>str_repeat('c',100),'bk_stage2_identity'=>$id1,
    'bk_stage2_compare'=>[$id1,$id2],'bk_stage2_notice'=>'saved','bk_observed_page'=>'3',
];
parse_str((string)parse_url(FunnelPanel::returnUrl(),PHP_URL_QUERY),$q);
check($q['page']==='bakata-funnel','return URL targets the funnel');
check($q['bk_q']==='camisa'&&$q['bk_category']==='Hogar','stage-1 filters preserved');
check($q['bk_stage2_layer']==='4'&&$q['bk_stage2_provider']==='Dropi','stage-2 filters preserved');
check($q['bk_stage2_cursor']===str_repeat('c',100),'cursor preserved');
check($q['bk_stage2_identity']===$id1,'identity preserved');
check($q['bk_stage2_compare']===[$id1,$id2],'comparison selection preserved');
check($q['bk_observed_page']==='3','observed page preserved');
check(!isset($q['bk_stage2_notice']),'notice is not a filter');
$_GET=['bk_stage2_identity'=>'no-es-hex','bk_stage2_layer'=>'0','bk_stage2_cursor'=>str_repeat('x',4097)];
parse_str((string)parse_url(FunnelPanel::returnUrl(),PHP_URL_QUERY),$q);
check(!isset($q['bk_stage2_identity'])&&!isset($q['bk_stage2_layer'])&&!isset($q['bk_stage2_cursor']),'invalid stage-2 values dropped');
$_GET=[];
echo "Return URL filter preservation PASS\n";

// Pagination/detail context: compare travels with the validated stage-2 args.
$args=priv('stage2QueryArgs')->invoke(null,['layer'=>2,'provider'=>'P','cursor'=>'cur','identity'=>$id1,'compare'=>[$id1,$id2]],false);
check($args===['bk_stage2_layer'=>2,'bk_stage2_provider'=>'P','bk_stage2_cursor'=>'cur','bk_stage2_compare'=>[$id1,$id2]],'compare preserved across pagination links');
echo "Stage-2 link context PASS\n";

// Structured cost form: read-only status header + uniform field hints.
// Presentation only: POST names, nonce, capability and validation are
// untouched; the header must show the loaded config SHAs and escape
// hostile values instead of echoing them raw.
$storeClass=\Bakata\Core\Intelligence\CommercialStage2Store::class;
$profitClass=\Bakata\Core\Intelligence\CommercialProfitability::class;
$GLOBALS['bk_test_options']=[];
$cfg=$storeClass::defaultConfig();
$cfg['profitability']['acquisition']['platform_fee_pct_bps']=250;
$cfg['profitability']['acquisition']['platform_fee_fixed_cop']=1000;
$cfg['profitability']['logistics']['default']['cod_pct_bps']=300;
$cfg['bos']['floor_confidence']=60;
$cfg['bos']['ceiling_risk']=80;
$GLOBALS['bk_test_options'][$storeClass::CONFIG_OPTION]=json_encode($cfg,JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE);
ob_start();priv('stage2CostDeclarationForm')->invoke(null,new $storeClass(null));$costForm=ob_get_clean();
check(str_contains($costForm,'id="bk-stage2-cost-declaration"'),'cost form keeps its id');
check(str_contains($costForm,'name="action" value="bakata_stage2_save_cost_declaration"'),'cost form keeps its admin-post action');
check(str_contains($costForm,'name="_wpnonce" value="bakata_stage2_save_cost_declaration"'),'cost form keeps its nonce field');
check(str_contains($costForm,'name="bk_costs[acquisition][mode]"'),'acquisition mode name preserved');
check(str_contains($costForm,'name="bk_cost_warehouses_json"')&&str_contains($costForm,'name="bk_cost_unit_costs_json"'),'advanced JSON names preserved');
check(str_contains($costForm,'name="bk_cost_provenance[')&&str_contains($costForm,'name="bk_cost_provisional"'),'provenance/provisional names preserved');
check(str_contains($costForm,'id="bk-stage2-cost-status"'),'status header rendered in the cost form');
check(strpos($costForm,'id="bk-stage2-cost-status"')<strpos($costForm,'bk_costs[acquisition][platform_fee_pct_bps]'),'status header sits above the cost fields');
check(str_contains($costForm,'config_version: <code class="bk-id">profitability-1.0.0</code>'),'header shows current config_version read-only');
check(str_contains($costForm,'>'.$profitClass::configSha256($cfg['profitability']).'</code>'),'header shows profitability SHA-256 in copyable code');
check(str_contains($costForm,'>'.$storeClass::configSha256($cfg).'</code>'),'header shows stage-2 config SHA-256 in copyable code');
check(str_contains($costForm,'BOS: bos-1.0.0'),'header shows BOS version read-only');
check(str_contains($costForm,'Confianza mínima G1: 60')&&str_contains($costForm,'Riesgo máximo G2: 80'),'header shows gate floors read-only');
check(str_contains($costForm,'>Provisional</span>'),'header shows provisional badge');
check(str_contains($costForm,'0/9 grupos completos'),'header shows summarize groups_complete/groups_total');
check(str_contains($costForm,'Adquisición y plataforma: 2/3 declarados'),'header shows per-group declared/total from summarize()');
check(str_contains($costForm,'Mensajería (tarifa por defecto): 1/5 declarados'),'header shows logistics declared/total from summarize()');
check(substr_count($costForm,'max="10000"')===13,'every bps input carries max="10000"');
check(substr_count($costForm,'max="'.$profitClass::MAX_MONEY_COP.'"')===11,'every money input carries the engine money max');
check($profitClass::MAX_MONEY_COP===10000000000,'money max mirrors CommercialProfitability::MAX_MONEY_COP');
check(substr_count($costForm,'bps; 250 bps = 2,50 %; vacío = pendiente (no cero)')===13,'every bps input shows the bps example and pending hint');
check(substr_count($costForm,'COP; vacío = pendiente (no cero)')===11,'every money input shows COP and the pending hint');
check(substr_count($costForm,'<input type="number"')===24,'all 24 numeric cost inputs render');
echo "Structured cost form header and hints PASS\n";

// Hostile header values: escaped strings, non-int floors never raw,
// SHAs still come from the existing engine getters.
$hostileCfg=$storeClass::defaultConfig();
$hostileCfg['profitability']['config_version']='"><script>alert(1)</script>';
$hostileCfg['bos']['version']='<script>bos</script>';
$hostileCfg['bos']['floor_confidence']='"><script>alert(2)</script>';
$hostileCfg['bos']['ceiling_risk']=['x'=>'<script>alert(3)</script>'];
$header=priv('stage2CostStatusHeader')->invoke(null,$hostileCfg,[]);
check(!str_contains($header,'<script>alert'),'hostile header values never inject markup');
check(str_contains($header,'&lt;script&gt;alert(1)&lt;/script&gt;'),'hostile config_version stays escaped');
check(str_contains($header,'&lt;script&gt;bos&lt;/script&gt;'),'hostile BOS version stays escaped');
check(substr_count($header,'sin configurar')>=2,'non-integer gate floors fall back to sin configurar, never raw');
check(str_contains($header,'>'.$profitClass::configSha256($hostileCfg['profitability']).'</code>'),'hostile header still shows the profitability SHA from the engine getter');
check(str_contains($header,'>'.$storeClass::configSha256($hostileCfg).'</code>'),'hostile header still shows the stage-2 SHA from the store getter');
echo "Cost status header hostile escaping PASS\n";

echo "Funnel product-first presentation PASS\n";
