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
