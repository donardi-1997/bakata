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

require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogPanel.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/AdminCharts.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/ObservedMarketEvidence.php';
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
check(str_contains($card,'SKU pendiente del contrato'),'SKU is honestly pending');
check(str_contains($card,'Umbral sin configurar'),'gate code translated');
check(!str_contains($card,'>Pasa<'),'not_configured is never Pasa');
check(str_contains($card,'checked="checked"'),'selected comparison is preserved');
check(!str_contains($card,'<img')&&!str_contains($card,'src='),'no image resource');
check(str_contains($card,'aria-label="Ver detalle de Producto 96"'),'detail link names the product');
check(str_contains($card,'https://example.test/wp-admin/admin.php'),'links stay local');
echo "Queue card honesty and local links PASS\n";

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

echo "Funnel product-first presentation PASS\n";
