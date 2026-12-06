<?php
/* Browser fixtures only. No outbound messages, AWS requests, WooCommerce writes or real customer data. */
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES')!=='1'
    || !in_array(wp_parse_url(home_url(),PHP_URL_HOST),['localhost','127.0.0.1'],true)) throw new RuntimeException('CI only');
$panel=\Bakata\Core\Intelligence\VisibleCatalogPanel::class;
$request=\Bakata\Core\Intelligence\ObservedResearchRequest::class;
$now=time();
$data=['schema'=>'bakata-dropify-visible-v1','captured_at'=>gmdate('Y-m-d\TH:i:s',$now).'.000Z','rows'=>[
    ['external_id'=>'961','sku'=>'UX-CI-961','title'=>'UX fixture candidato','display_price'=>'7.000','suggested_price'=>'17.000','display_stock'=>'12','category'=>'Hogar','warehouse'=>'Norte','store'=>'CI fixture'],
    ['external_id'=>'962','sku'=>'UX-CI-962','title'=>'UX fixture retenido','display_price'=>'8.000','suggested_price'=>'18.000','display_stock'=>'0','category'=>'Hogar','warehouse'=>'Norte','store'=>'CI fixture'],
]];
$decoded=$panel::decode(json_encode($data,JSON_THROW_ON_ERROR),$now);
if ($panel::persist($decoded,1)['inserted']!==2) throw new RuntimeException('Fixture already exists');
$row=$panel::observedSearch(['bk_q'=>'UX-CI-961'],1,$now)['rows'][0];
$latest=$panel::observedLatest($row['identity']);
if ($request::request($latest['identity'],$latest['observed_at'],$latest['digest'],1,$now)!=='saved') throw new RuntimeException('Fixture request');
$db=new \Bakata\Core\WhatsApp\WpdbDb($GLOBALS['wpdb']);
(new \Bakata\Core\WhatsApp\Migrator($db))->migrate();
$store=new \Bakata\Core\WhatsApp\Store($db,new \Bakata\Core\WhatsApp\SystemClock(),\Bakata\Core\WhatsApp\Config::fromWordPress());
foreach (['paused','ai','human'] as $mode) {
    $contact=$store->contact('CO.UxFixture'.$mode,null,'UX fixture '.$mode);
    $conversation=$store->conversation((int)$contact['id']);
    $store->setMode((int)$conversation['id'],$mode,$mode==='human'?1:null,'ci-fixture');
    $store->addMessage($conversation,'in','text','Mensaje sintético <script>fixture</script>','customer');
}
echo "Intelligence UX local fixtures ready.\n";
