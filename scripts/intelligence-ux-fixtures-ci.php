<?php
/* Browser fixtures only. No outbound messages, AWS requests, WooCommerce writes or real customer data. */
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES')!=='1'
    || !in_array(wp_parse_url(home_url(),PHP_URL_HOST),['localhost','127.0.0.1'],true)) throw new RuntimeException('CI only');
$panel=\Bakata\Core\Intelligence\VisibleCatalogPanel::class;
$request=\Bakata\Core\Intelligence\ObservedResearchRequest::class;
$now=time();
wp_set_current_user(1);
$data=['schema'=>'bakata-dropify-visible-v1','captured_at'=>gmdate('Y-m-d\TH:i:s',$now).'.000Z','rows'=>[
    ['external_id'=>'961','sku'=>'UX-CI-961','title'=>'UX fixture candidato','display_price'=>'7.000','suggested_price'=>'17.000','display_stock'=>'12','category'=>'Hogar','warehouse'=>'Norte','store'=>'CI fixture'],
    ['external_id'=>'962','sku'=>'UX-CI-962','title'=>'UX fixture retenido','display_price'=>'8.000','suggested_price'=>'18.000','display_stock'=>'0','category'=>'Hogar','warehouse'=>'Norte','store'=>'CI fixture'],
]];
$decoded=$panel::decode(json_encode($data,JSON_THROW_ON_ERROR),$now);
if ($panel::persist($decoded,1)['inserted']!==2) throw new RuntimeException('Fixture already exists');
$row=$panel::observedSearch(['bk_q'=>'UX-CI-961'],1,$now)['rows'][0];
$latest=$panel::observedLatest($row['identity']);
if ($request::request($latest['identity'],$latest['observed_at'],$latest['digest'],1,$now)!=='saved') throw new RuntimeException('Fixture request');
$batchFixture=$data;
$batchFixture['rows']=[];
foreach (['963','964'] as $id) {
    $candidate=$data['rows'][0];$candidate['external_id']=$id;$candidate['sku']='BATCH-CI-'.$id;$candidate['title']='Batch fixture '.$id;
    $batchFixture['rows'][]=$candidate;
}
if ($panel::persist($panel::decode(json_encode($batchFixture,JSON_THROW_ON_ERROR),$now),1)['inserted']!==2) throw new RuntimeException('Batch fixture already exists');
/* Product First stage-2 browser fixture (CI-only, synthetic data only).
 * Real evaluation path, not hand-inserted stage-2 rows: two v2 catalog
 * rows shaped to pass the default stage-1 thresholds (same price/stock
 * arithmetic as S2A/S2B in scripts/test-commercial-stage2-persistence-ci.php:
 * spread >= 23000, suggested within 32700..90000, stock >= 29), then the
 * real prequalification and stage-2 stores evaluate them in this disposable
 * sandbox with a declared test config (unit costs by identity; BOS floors
 * null, so G1/G2 stay not_configured). The store name deliberately differs
 * from 'CI fixture' so the persistent-export journey (identities 961-964
 * only) stays unchanged. No customer data, no provider contact. */
$stage2FixtureData=['schema'=>'bakata-dropify-visible-v2','captured_at'=>gmdate('Y-m-d\TH:i:s',$now).'.000Z','rows'=>[
    ['external_id'=>'971','sku'=>'PF-CI-971','title'=>'Product First fixture uno','display_price'=>'60.000','suggested_price'=>'90.000','display_stock'=>'100','category'=>'Product First CI','warehouse'=>'Norte','store'=>'CI stage2 fixture','supplier_store_id'=>'991'],
    ['external_id'=>'972','sku'=>'PF-CI-972','title'=>'Product First fixture dos','display_price'=>'66.000','suggested_price'=>'90.000','display_stock'=>'50','category'=>'Product First CI','warehouse'=>'Norte','store'=>'CI stage2 fixture','supplier_store_id'=>'991'],
]];
$stage2Decoded=$panel::decode(json_encode($stage2FixtureData,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE),$now);
if ($panel::persist($stage2Decoded,1)!==['inserted'=>2,'replayed'=>0]) throw new RuntimeException('Stage-2 fixture catalog rows already exist');
$stage2IdsBySku=[];
foreach($stage2Decoded as $r){$payload=json_decode($r['payload'],true,12,JSON_THROW_ON_ERROR);$stage2IdsBySku[$payload['sku']]=$r['identity'];}
$idPfA=$stage2IdsBySku['PF-CI-971']??'';$idPfB=$stage2IdsBySku['PF-CI-972']??'';
if ($idPfA===''||$idPfB==='') throw new RuntimeException('Stage-2 fixture identities missing');
$prequalStore=new \Bakata\Core\Intelligence\CommercialPrequalificationStore($GLOBALS['wpdb']);
$prequalStore->install();
$s1Run=$prequalStore->runAll(100);
if (($s1Run['done']??false)!==true) throw new RuntimeException('Stage-1 fixture run incomplete: '.json_encode($s1Run));
foreach ([$idPfA,$idPfB] as $pfId) {
    $pfResult=$prequalStore->getResult($pfId);
    if (!is_array($pfResult)||($pfResult['status']??null)!=='apto') throw new RuntimeException('Stage-2 fixture identity is not stage-1 apto');
}
$stage2Store=new \Bakata\Core\Intelligence\CommercialStage2Store($GLOBALS['wpdb']);
$stage2Cfg=[
    'schema'=>'bakata-stage2-config-v1',
    'profitability'=>[
        'schema'=>'bakata-commercial-profitability-v1',
        'config_version'=>'profitability-1.0.0',
        'acquisition'=>['mode'=>'sale_price_payable','platform_fee_pct_bps'=>250,'platform_fee_fixed_cop'=>1000],
        'acquisition_unit_costs_cop'=>[$idPfA=>35000,$idPfB=>38000],
        'logistics'=>['default'=>['outbound_cop'=>12000,'return_freight_cop'=>10000,'cod_fixed_cop'=>3000,'cod_pct_bps'=>300,'insurance_cop'=>2000],'by_warehouse'=>[]],
        'handling'=>['packaging_cop'=>2000,'handling_cop'=>1500],
        'scenarios'=>[
            'conservative'=>['refusal_bps'=>3000,'return_bps'=>1000,'cac_cop_per_dispatched'=>8000,'recovery_pct_bps'=>5000],
            'base'=>['refusal_bps'=>2000,'return_bps'=>500,'cac_cop_per_dispatched'=>5000,'recovery_pct_bps'=>5000],
            'favorable'=>['refusal_bps'=>1500,'return_bps'=>200,'cac_cop_per_dispatched'=>3000,'recovery_pct_bps'=>6000],
        ],
        'prepaid_mix_bps'=>0,
        'gateway'=>null,
        'provisional'=>false,
    ],
    'bos'=>['version'=>'bos-1.0.0','floor_confidence'=>null,'ceiling_risk'=>null],
];
if ($stage2Store->saveConfig($stage2Cfg)!==true) throw new RuntimeException('Stage-2 fixture config rejected');
$stage2Store->install();
$s2Run=$stage2Store->runAll(100);
if (($s2Run['done']??false)!==true||($s2Run['scanned']??null)!==2||($s2Run['changed']??null)!==2) throw new RuntimeException('Stage-2 fixture run unexpected: '.json_encode($s2Run));
foreach ([$idPfA=>'PF-CI-971',$idPfB=>'PF-CI-972'] as $pfId=>$pfSku) {
    $pfRecord=$stage2Store->getResult($pfId);
    if (!is_array($pfRecord)||($pfRecord['sku']??null)!==$pfSku
        ||($pfRecord['gates']??null)!==['G0'=>true,'G1'=>'not_configured','G2'=>'not_configured']
        ||($pfRecord['profitability']['base']['status']??null)!=='computed'
        ||($pfRecord['commercial_authorized']??null)!==false) throw new RuntimeException('Stage-2 fixture record mismatch for '.$pfSku);
}
$at=gmdate('Y-m-d\TH:i:s',$now).'+00:00';
$status=['schema'=>'bakata-catalog-capture-status-v1','published_at'=>$now,'source_sha'=>str_repeat('a',40),
    'capture'=>['discovered'=>2,'captured_pages'=>1,'captured_observations'=>2,'new'=>2,'updated'=>0,
        'unchanged'=>0,'pending_reference'=>9997,'failed_windows'=>0,'uncertain_windows'=>0,
        'duplicates'=>0,'repeated_observations'=>0,'stock_unknown'=>1,'speed_products_per_hour'=>1200.0,
        'last_checkpoint_at'=>$at,'eta_seconds'=>3600,'eta_basis'=>'reference','next_page'=>2,
        'state'=>'incomplete','reference_total'=>9999,'coverage_verified'=>false,
        'provider_total_verified'=>false,'global_snapshot'=>false],
    'history'=>[['window'=>1,'run'=>'pilot-uxfixture','kind'=>'runtime','pages'=>1,'products'=>2,
        'captured_at'=>$at,'reader_state'=>'reader-disabled-verified',
        'aws_services'=>['sts','rolesanywhere','scheduler']]],
    'components'=>['reader'=>'disabled-verified','aws'=>['sts'=>'verified',
        'rolesanywhere'=>'verified','scheduler'=>'verified','secretsmanager'=>'unknown']]];
$panel::storeStatus($status,$now);
$db=new \Bakata\Core\WhatsApp\WpdbDb($GLOBALS['wpdb']);
(new \Bakata\Core\WhatsApp\Migrator($db))->migrate();
$store=new \Bakata\Core\WhatsApp\Store($db,new \Bakata\Core\WhatsApp\SystemClock(),\Bakata\Core\WhatsApp\Config::fromWordPress());
foreach (['paused','ai','human'] as $mode) {
    $contact=$store->contact('CO.UxFixture'.$mode,null,'UX fixture '.$mode);
    $conversation=$store->conversation((int)$contact['id']);
    $store->setMode((int)$conversation['id'],$mode,$mode==='human'?1:null,'ci-fixture');
    $store->addMessage($conversation,'in','text','Mensaje sintético <script>fixture</script>','customer');
}
// An approved advertising message and people who accepted offers, for the campaigns section.
$policy=new \Bakata\Core\WhatsApp\Policy($store,$store->config,$store->clock);
foreach (['paused','ai','human'] as $mode) {
    $policy->consent((int)$store->contact('CO.UxFixture'.$mode,null)['id'],'marketing',true,'checkout');
}
$store->upsertTemplate(['name'=>'ux_fixture_promo','language'=>'es_CO','category'=>'MARKETING','status'=>'APPROVED','purpose'=>'marketing',
    'components'=>\Bakata\Core\WhatsApp\Store::json([['type'=>'BODY','text'=>'Hola {{1}}, hay {{2}} en hogar.'],['type'=>'FOOTER','text'=>'Responde BAJA para no recibir más ofertas']]),
    'quality'=>'','meta_id'=>'','reason'=>'','synced_at'=>time()]);
echo "Intelligence UX local fixtures ready.\n";
