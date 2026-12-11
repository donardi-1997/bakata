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
    'product_ref'=>'dropi-12-345','action'=>'scale','margin_bps'=>2000,'risk_flags'=>[],
    'as_of'=>$now-60,'evidence_as_of'=>$now-60,'published'=>true,'commercially_authorized'=>true,
    'price_verified'=>true,'stock_verified'=>true,'availability_verified'=>true,
    'profitability_evidence_ref'=>'prof-1','logistics_evidence_ref'=>'log-1','evidence_refs'=>['e1'],
],$over);
$v1Fact=['external_id'=>'345','sku'=>'SKU-1','name'=>'Camisa','price_minor'=>1000000,'in_stock'=>true,'url'=>'https://shop.example.co/p/1'];

// Delegation: A2's joinFact is the single identity validator and receives the row SKU.
$calls=[];
$spy=static function(string $ref,array $fact,?string $sku) use (&$calls):array{
    $calls[]=['ref'=>$ref,'external'=>$fact['external_id']??null,'sku'=>$sku];
    return ['exact'=>true,'external_id_match'=>true,'store_match'=>true,'sku_match'=>true,'reason'=>null];
};
$result=(new AuthorizedRecommendationJoin($spy))->join([$row()],[$v1Fact],$policy,$now);
co(count($result['joined'])===1,'a delegated exact assessment joins');
co($calls===[['ref'=>'dropi-12-345','external'=>'345','sku'=>null]],'joinFact receives ref, fact and optional SKU');
co($result['joined'][0]['exact']===true,'exactness is propagated');
$calls=[];(new AuthorizedRecommendationJoin($spy))->join([$row(['sku'=>'SKU-1'])],[$v1Fact],$policy,$now);
co($calls[0]['sku']==='SKU-1','row SKU is passed for verification');

// Non-exact assessments abstain with A2's reason, never declaring a match.
foreach(['supplier-store-unbound','sku-mismatch','invalid-product-ref'] as $reason){
    $assessment=static fn():array=>['exact'=>false,'external_id_match'=>true,'store_match'=>false,'sku_match'=>true,'reason'=>$reason];
    $abstained=(new AuthorizedRecommendationJoin($assessment))->join([$row()],[$v1Fact],$policy,$now)['abstained'];
    co($abstained[0]['reason']===$reason,'reason propagated: '.$reason);
}
$noMatch=static fn():array=>['exact'=>false,'external_id_match'=>false,'store_match'=>false,'sku_match'=>true,'reason'=>'external-id-mismatch'];
co((new AuthorizedRecommendationJoin($noMatch))->join([$row()],[$v1Fact],$policy,$now)['abstained'][0]['reason']==='external-id-mismatch','external mismatch abstains');

// Ambiguity: two facts matching the same reference are never resolved by guessing.
$ambiguous=(new AuthorizedRecommendationJoin($spy))->join([$row()],[$v1Fact,array_merge($v1Fact,['sku'=>'SKU-X'])],$policy,$now);
co($ambiguous['abstained'][0]['reason']==='ambiguous_catalog_match','ambiguous facts abstain');

// Policy absent, unapproved or expired mid-conversation.
co((new AuthorizedRecommendationJoin($spy))->join([$row()],[$v1Fact],null,$now)['abstained'][0]['reason']==='policy-missing','missing policy');
co((new AuthorizedRecommendationJoin($spy))->join([$row()],[$v1Fact],array_merge($policy,['approved'=>false]),$now)['abstained'][0]['reason']==='policy-unapproved','unapproved policy');
co((new AuthorizedRecommendationJoin($spy))->join([$row()],[$v1Fact],array_merge($policy,['valid_until'=>$now-1]),$now)['abstained'][0]['reason']==='policy-expired','expired policy');

// Evidence age, future or absent.
co((new AuthorizedRecommendationJoin($spy))->join([$row(['evidence_as_of'=>$now-7200])],[$v1Fact],$policy,$now)['abstained'][0]['reason']==='evidence_stale','stale evidence');
co((new AuthorizedRecommendationJoin($spy))->join([$row(['evidence_as_of'=>$now+600])],[$v1Fact],$policy,$now)['abstained'][0]['reason']==='evidence_future','future evidence');
co((new AuthorizedRecommendationJoin($spy))->join([$row(['evidence_as_of'=>0])],[$v1Fact],$policy,$now)['abstained'][0]['reason']==='evidence_missing','missing evidence');

// Every authorization flag is mandatory.
foreach(['published','commercially_authorized','price_verified','stock_verified','availability_verified'] as $flag){
    co((new AuthorizedRecommendationJoin($spy))->join([$row([$flag=>false])],[$v1Fact],$policy,$now)['abstained'][0]['reason']==='not_authorized_'.$flag,'flag required: '.$flag);
}

// Fact availability after an exact assessment.
$outOfStock=[array_merge($v1Fact,['in_stock'=>false])];
co((new AuthorizedRecommendationJoin($spy))->join([$row()],$outOfStock,$policy,$now)['abstained'][0]['reason']==='catalog_fact_unavailable','unavailable fact');
$noPrice=[array_merge($v1Fact,['price_minor'=>0])];
co((new AuthorizedRecommendationJoin($spy))->join([$row()],$noPrice,$policy,$now)['abstained'][0]['reason']==='catalog_fact_unavailable','missing price');

// The full A2 evaluation can be injected and its rejection is honored.
$rejecting=new AuthorizedRecommendationJoin($spy,static fn():array=>['authorized'=>false]);
co($rejecting->join([$row()],[$v1Fact],$policy,$now)['abstained'][0]['reason']==='policy_rejected','injected policy rejection');

// Without A2's class the default fails closed instead of assuming identity.
co((new AuthorizedRecommendationJoin())->join([$row()],[$v1Fact],$policy,$now)['abstained'][0]['reason']==='intelligence-unavailable','default fails closed without A2');

// When A2's published joinFact is present, exercise the real v1/v2 semantics.
$readerFile=__DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CustomerServiceCatalogReader.php';
if(is_file($readerFile)&&str_contains((string)file_get_contents($readerFile),'function joinFact')){
    require_once $readerFile;
    $real=new AuthorizedRecommendationJoin();
    co($real->join([$row()],[$v1Fact],$policy,$now)['abstained'][0]['reason']==='supplier-store-unbound','v1 fact never matches exactly');
    $v2Fact=$v1Fact+['supplier_store_id'=>'12'];
    co(count($real->join([$row()],[$v2Fact],$policy,$now)['joined'])===1,'v2 fact with store id joins exactly');
    co($real->join([$row(['sku'=>'SKU-9'])],[$v2Fact],$policy,$now)['abstained'][0]['reason']==='sku-mismatch','real SKU mismatch');
    co($real->join([$row(['product_ref'=>'no-dropi'])],[$v2Fact],$policy,$now)['abstained'][0]['reason']==='invalid-product-ref','real invalid reference');

    // Catalog schema v2 (A2 #510): supplier_store_id flows through Intelligence facts.
    $v2Row=['sku'=>'SKU-1','title'=>'Camisa','display_price_minor'=>1000000,'stock_reported'=>2,
        'external_id'=>'345','supplier_store_id'=>'12','commercial_authorized'=>false];
    $mappedV2=IntelligenceCatalogSource::facts($v2Row);
    co($mappedV2['supplier_store_id']==='12','v2 fact carries the supplier store id');
    co(count($real->join([$row()],[$mappedV2],$policy,$now)['joined'])===1,'v2 fact joins exactly through the real contract');
    co($real->join([$row(['sku'=>'SKU-9'])],[$mappedV2],$policy,$now)['abstained'][0]['reason']==='sku-mismatch','v2 SKU mismatch');
    co(IntelligenceCatalogSource::facts(array_merge($v2Row,['supplier_store_id'=>'0']))===null,'invalid store id is dropped');
    co(IntelligenceCatalogSource::facts(array_merge($v2Row,['supplier_store_id'=>'12x']))===null,'non-numeric store id is dropped');
    echo "BCC recommendation join: real joinFact exercised\n";
} else {
    echo "BCC recommendation join: SKIP real joinFact (A2 PR #501 not in main)\n";
}

co((new AuthorizedRecommendationJoin($spy))->join([$row()],[$v1Fact],$policy,$now)===(new AuthorizedRecommendationJoin($spy))->join([$row()],[$v1Fact],$policy,$now),'deterministic');

echo "BCC recommendation join: OK\n";
