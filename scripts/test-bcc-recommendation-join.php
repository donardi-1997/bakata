<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Assist.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Catalog.php';
use Bakata\Core\WhatsApp\{AuthorizedRecommendationJoin,IntelligenceCatalogSource};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC recommendation join: '.$label);}

$now=1700000000;
$policy=['schema'=>'bakata-recommendation-policy-v2','approved'=>true,'approval_ref'=>'op-ref-1',
    'valid_until'=>$now+3600,'max_age_seconds'=>3600,'allowed_actions'=>['scale'],
    'min_margin_bps'=>1000,'allowed_risk_flags'=>[],'criterion_version'=>'customer-recommendation-criterion-v1'];
$row=static fn(array $over=[]):array=>array_merge([
    'product_ref'=>'dropi-store1-EXT-1','action'=>'scale','margin_bps'=>2000,'risk_flags'=>[],
    'as_of'=>$now-60,'evidence_as_of'=>$now-60,'published'=>true,'commercially_authorized'=>true,
    'price_verified'=>true,'stock_verified'=>true,'availability_verified'=>true,
    'profitability_evidence_ref'=>'prof-1','logistics_evidence_ref'=>'log-1','evidence_refs'=>['e1'],
],$over);
$facts=[
    ['external_id'=>'EXT-1','sku'=>'SKU-1','name'=>'Camisa','price_minor'=>1000000,'in_stock'=>true,'url'=>'https://shop.example.co/p/1'],
    ['external_id'=>'EXT-2','sku'=>'SKU-2','name'=>'Gorra','price_minor'=>500000,'in_stock'=>true,'url'=>''],
];
$join=new AuthorizedRecommendationJoin();

// Match: explicit product_ref suffix, no title matching, safe output.
$result=$join->join([$row()],$facts,$policy,$now);
co(count($result['joined'])===1&&$result['abstained']===[],'matching recommendation joins');
$item=$result['joined'][0];
co($item['sku']==='SKU-1'&&$item['price_minor']===1000000&&$item['policy_ref']==='op-ref-1','joined with current facts');
co(!array_key_exists('identity',$item)&&!array_key_exists('title',$item)&&!array_key_exists('margin_bps',$item),'no internal identity or margin exported');

// SKU discrepancy when the row carries a SKU.
co($join->join([$row(['sku'=>'SKU-9'])],$facts,$policy,$now)['abstained'][0]['reason']==='sku_mismatch','SKU mismatch abstains');

// Policy absent, unapproved or expired.
co($join->join([$row()],$facts,null,$now)['policy_state']==='policy-missing','missing policy state');
co($join->join([$row()],$facts,null,$now)['abstained'][0]['reason']==='policy-missing','missing policy abstains');
co($join->join([$row()],$facts,array_merge($policy,['approved'=>false]),$now)['abstained'][0]['reason']==='policy-unapproved','unapproved policy abstains');
co($join->join([$row()],$facts,array_merge($policy,['valid_until'=>$now-1]),$now)['abstained'][0]['reason']==='policy-expired','expired policy abstains mid-conversation');

// Evidence age and future.
co($join->join([$row(['evidence_as_of'=>$now-7200])],$facts,$policy,$now)['abstained'][0]['reason']==='evidence_stale','stale evidence abstains');
co($join->join([$row(['evidence_as_of'=>$now+600])],$facts,$policy,$now)['abstained'][0]['reason']==='evidence_future','future evidence abstains');
co($join->join([$row(['evidence_as_of'=>0])],$facts,$policy,$now)['abstained'][0]['reason']==='evidence_missing','missing evidence abstains');

// Required authorization flags.
foreach(['published','commercially_authorized','price_verified','stock_verified','availability_verified'] as $flag){
    co($join->join([$row([$flag=>false])],$facts,$policy,$now)['abstained'][0]['reason']==='not_authorized_'.$flag,'flag required: '.$flag);
}

// Catalog matching failures.
co($join->join([$row(['product_ref'=>'dropi-store1-EXT-9'])],$facts,$policy,$now)['abstained'][0]['reason']==='no_catalog_match','unknown external id abstains');
co($join->join([$row(['product_ref'=>'EXT-1'])],$facts,$policy,$now)['abstained'][0]['reason']==='no_catalog_match','non-dropi reference abstains');
$ambiguous=array_merge($facts,[['external_id'=>'EXT-1','sku'=>'SKU-X','name'=>'Otra','price_minor'=>1,'in_stock'=>true,'url'=>'']]);
co($join->join([$row()],$ambiguous,$policy,$now)['abstained'][0]['reason']==='ambiguous_catalog_match','ambiguous match abstains');
$outOfStock=[['external_id'=>'EXT-1','sku'=>'SKU-1','name'=>'Camisa','price_minor'=>1000000,'in_stock'=>false,'url'=>'']];
co($join->join([$row()],$outOfStock,$policy,$now)['abstained'][0]['reason']==='catalog_fact_unavailable','unavailable fact abstains');
$noPrice=[['external_id'=>'EXT-1','sku'=>'SKU-1','name'=>'Camisa','price_minor'=>0,'in_stock'=>true,'url'=>'']];
co($join->join([$row()],$noPrice,$policy,$now)['abstained'][0]['reason']==='catalog_fact_unavailable','missing price abstains');

// The full A2 evaluation can be injected and its rejection is honored.
$rejecting=new AuthorizedRecommendationJoin(static fn(array $row,?array $policy,int $now):array=>['authorized'=>false]);
co($rejecting->join([$row()],$facts,$policy,$now)['abstained'][0]['reason']==='policy_rejected','injected policy rejection abstains');

// Intelligence facts carry external_id but never authorization.
$observed=IntelligenceCatalogSource::facts(['sku'=>'SKU-1','title'=>'Camisa','display_price_minor'=>1000,
    'stock_reported'=>2,'external_id'=>'EXT-1','commercial_authorized'=>false]);
co($observed['external_id']==='EXT-1'&&$observed['commercial_authorized']===false,'observed fact carries the join key without authorization');
co(IntelligenceCatalogSource::facts(['sku'=>'SKU-1','title'=>'Camisa','display_price_minor'=>1000,
    'stock_reported'=>2,'external_id'=>'EXT-1','commercial_authorized'=>true])===null,'a source authorization claim is rejected');

// Deterministic output.
co($join->join([$row()],$facts,$policy,$now)===$join->join([$row()],$facts,$policy,$now),'deterministic');

echo "BCC recommendation join: OK\n";
