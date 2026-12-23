<?php
// Run inside WordPress: wp eval-file /tmp/test-bcc-runtime.php
if (!defined('ABSPATH')) { echo "BCC runtime test requires WordPress; skipped outside wp eval.\n"; exit(0); }

use Bakata\Core\WhatsApp\{Automations,BudgetGuard,CircuitBreaker,Config,Dispatcher,FixedClock,
    InboundProcessor,IntelligenceProjection,LogisticsGateway,LogisticsNotifications,Marketing,Metrics,Policy,Privacy,Runtime,SimulatedSender,Store,WooOrderGateway,OrderActions,WpdbDb};

function rt(bool $ok,string $label):void { if(!$ok) throw new RuntimeException('runtime: '.$label); echo "ok: $label\n"; }

$suffix=substr(hash('sha256',microtime(true).random_int(1,PHP_INT_MAX)),0,12);
$bsuid='CO.runtime'.$suffix;
$wamid='wamid.runtime.'.$suffix;
$db=new WpdbDb($GLOBALS['wpdb']);

rt(class_exists(\Bakata\Core\WhatsApp\Admin::class),'Admin class loaded');
rt(class_exists(\Bakata\Core\WhatsApp\Rest::class),'REST class loaded');
foreach(['contacts','conversations','messages','inbox','outbox','consents','suppression','templates','audit','carts','campaigns','attributions','counters'] as $name)
    rt($db->one('SHOW TABLES LIKE ?',[$db->table($name)])!==null,'table '.$name);

// Official webhook route: handshake, HMAC and atomic receipt deduplication.
$routes=rest_get_server()->get_routes();rt(isset($routes['/bakata-bcc/v1/webhook']),'webhook route registered');
if(!defined('BAKATA_BCC_VERIFY_TOKEN'))define('BAKATA_BCC_VERIFY_TOKEN','runtime-verify');
if(!defined('BAKATA_BCC_APP_SECRET'))define('BAKATA_BCC_APP_SECRET','runtime-secret');
$request=new WP_REST_Request('GET','/bakata-bcc/v1/webhook');
$request->set_query_params(['hub_mode'=>'subscribe','hub_verify_token'=>'runtime-verify','hub_challenge'=>'runtime123']);
$response=rest_get_server()->dispatch($request);rt($response->get_status()===200&&$response->get_data()==='runtime123','webhook handshake');
$raw=json_encode(['object'=>'whatsapp_business_account','entry'=>[['changes'=>[['field'=>'messages','value'=>[
    'metadata'=>['phone_number_id'=>'1'],'messages'=>[['from_user_id'=>$bsuid,'id'=>$wamid,'type'=>'text','text'=>['body'=>'Hola runtime']]]]]]]]]);
$request=new WP_REST_Request('POST','/bakata-bcc/v1/webhook');$request->set_body($raw);
$request->set_header('x-hub-signature-256','sha256='.hash_hmac('sha256',$raw,'runtime-secret'));
$response=rest_get_server()->dispatch($request);rt($response->get_status()===200&&$response->get_data()['accepted']===1,'signed inbound webhook');
$response=rest_get_server()->dispatch($request);rt($response->get_data()['accepted']===0,'webhook deduplication');

// Persistent worker processing on MariaDB.
$runtimeConfig=Config::fromWordPress();$runtimeStore=new Store($db,new \Bakata\Core\WhatsApp\SystemClock(),$runtimeConfig);
$runtimePolicy=new Policy($runtimeStore,$runtimeConfig,new \Bakata\Core\WhatsApp\SystemClock());
$processor=new InboundProcessor($runtimeStore,$runtimeConfig,$runtimePolicy);foreach($runtimeStore->claim('inbox') as $job)$processor->processOne($job);
$contact=$db->one('SELECT * FROM '.$db->table('contacts').' WHERE bsuid=?',[$bsuid]);rt($contact!==null,'runtime contact persisted');
$conversation=$db->one('SELECT * FROM '.$db->table('conversations').' WHERE contact_id=?',[(int)$contact['id']]);rt($conversation!==null,'runtime conversation persisted');
rt((int)$db->one('SELECT COUNT(*) n FROM '.$db->table('messages').' WHERE contact_id=?',[(int)$contact['id']])['n']===1,'runtime message persisted');

// Simulated outbox, budget and metrics. No network request or live flag.
$clock=new FixedClock(strtotime('2026-12-01 15:00:00 UTC'));
$safeConfig=new Config(['monthly_budget_minor'=>1000,'price_utility_minor'=>25],static fn(string $n):?string=>$n==='HASH_KEY'?'runtime-key':null);
$store=new Store($db,$clock,$safeConfig);$policy=new Policy($store,$safeConfig,$clock);
$sendContact=$store->contact('CO.send'.$suffix,null,'Runtime Send');$sendConversation=$store->conversation((int)$sendContact['id']);
$out=$store->enqueue('runtime:'.$suffix,(int)$sendContact['id'],'utility','template',['simulation'=>true,'text'=>'fixture'],'runtime',null,(int)$sendConversation['id']);
$sender=new SimulatedSender();$dispatch=new Dispatcher($store,$policy,$safeConfig,$clock,$sender,new CircuitBreaker($store,$safeConfig,$clock),new BudgetGuard($store,$safeConfig));
$dispatchResult=$dispatch->run();rt($dispatchResult['sent']===1&&count($sender->sent)===1,'simulated outbox dispatched');
rt($store->outbox((int)$out['id'])['status']==='sent','outbox persisted sent');
$metrics=(new Metrics($store))->snapshot($clock->now()-10,$clock->now()+10);
rt($metrics['messages']>=1&&$metrics['sent']>=1&&$metrics['cost_minor']===0,'metrics read runtime outbox');

// Consent-gated cart recovery planning.
$automation=new Automations($store,$policy,$safeConfig,$clock);$cartKey=substr(hash('sha256','cart'.$suffix),0,32);
$cartId=$automation->upsertCart($cartKey,(int)$sendContact['id'],null,4590000,[['sku'=>'RUNTIME-1','qty'=>1]]);
$clock->advance(86401);rt($automation->recoveryPlan()===[],'cart recovery blocked without consent');
$policy->consent((int)$sendContact['id'],'marketing',true,'runtime_fixture');
rt(count($automation->recoveryPlan())===1,'consented cart recovery planned');$automation->markPlanned($cartId);

// Privacy export and erase: encrypted/hash identity never appears in export.
$export=(new Privacy($store,$safeConfig))->exportContact((int)$sendContact['id']);
rt($export['contact']['phone_hash']===null&&$export['contact']['phone_enc']===null,'privacy export redacts secrets');
$erased=(new Privacy($store,$safeConfig))->eraseContact((int)$sendContact['id'],'runtime');
rt($store->contactById((int)$sendContact['id'])['bsuid']===null,'privacy erase anonymizes contact');

// WooCommerce CRUD/HPOS order adapter; processing COD is not payment evidence.
rt(class_exists(\WooCommerce::class)&&function_exists('wc_create_order'),'WooCommerce runtime active');
$order=wc_create_order();$order->set_billing_phone('3001112233');$order->set_payment_method('cod');$order->set_status('pending');$order->save();
$gateway=new WooOrderGateway();$orderData=$gateway->get($order->get_id());rt($orderData!==null&&$orderData['billing_phone']==='573001112233'&&$orderData['payment_method']==='cod','Woo CRUD order read includes payment method');
$orderContact=$store->contact('CO.order'.$suffix,'573001119999');$orderResult=(new OrderActions($gateway,$store,$safeConfig))->confirmCod($order->get_id(),(int)$orderContact['id'],'runtime-order:'.$suffix);
rt(($orderResult['simulated']??false)===true&&wc_get_order($order->get_id())->get_status()==='pending','order mutation blocked by default');
$liveConfig=new Config(['order_writes'=>true],static fn(string $n):?string=>$n==='HASH_KEY'?'runtime-key':null);$liveActions=new OrderActions($gateway,$store,$liveConfig);
$liveResult=$liveActions->confirmCod($order->get_id(),(int)$orderContact['id'],'runtime-order-live:'.$suffix);
rt(($liveResult['retryable']??false)===true&&wc_get_order($order->get_id())->get_status()==='pending'&&!wc_get_order($order->get_id())->is_paid(),'unpaid Woo COD is not moved to processing');
$retryResult=$liveActions->confirmCod($order->get_id(),(int)$orderContact['id'],'runtime-order-live:'.$suffix);
rt(($retryResult['retryable']??false)===true&&wc_get_order($order->get_id())->get_status()==='pending','known unchanged Woo order keeps same-key retry possible');
$nonCodOrder=wc_create_order();$nonCodOrder->set_payment_method('bacs');$nonCodOrder->set_status('pending');$nonCodOrder->save();
$nonCodResult=$liveActions->confirmCod($nonCodOrder->get_id(),(int)$orderContact['id'],'runtime-order-noncod:'.$suffix);
rt(($nonCodResult['reason']??'')==='payment_method_not_cod'&&wc_get_order($nonCodOrder->get_id())->get_status()==='pending','non-COD Woo order remains pending');
$processingOrderSnapshot=static function($stored): array {
    $items=[];
    foreach($stored->get_items('line_item') as $itemId=>$item) {
        $items[(int)$itemId]=[
            'product_id'=>(int)$item->get_product_id(),
            'variation_id'=>(int)$item->get_variation_id(),
            'quantity'=>(float)$item->get_quantity(),
            'subtotal'=>(string)$item->get_subtotal(),
            'total'=>(string)$item->get_total(),
        ];
    }
    $paidAt=$stored->get_date_paid();
    return [
        'status'=>$stored->get_status(),
        'payment_method'=>$stored->get_payment_method(),
        'date_paid'=>$paidAt?$paidAt->getTimestamp():null,
        'total'=>(string)$stored->get_total(),
        'transaction_id'=>$stored->get_transaction_id(),
        'total_refunded'=>(string)$stored->get_total_refunded(),
        'items'=>$items,
    ];
};
$unpaidProcessingCod=wc_create_order();
try {
    $unpaidProcessingCod->set_total('45900');$unpaidProcessingCod->set_payment_method('cod');$unpaidProcessingCod->set_status('processing');$unpaidProcessingCod->set_date_paid(null);$unpaidProcessingCod->save();
    $unpaidProcessingBefore=$processingOrderSnapshot(wc_get_order($unpaidProcessingCod->get_id()));
    $unpaidProcessingDedupe='runtime-order-processing-cod:'.$suffix;
    $unpaidProcessingResult=$liveActions->confirmCod($unpaidProcessingCod->get_id(),(int)$orderContact['id'],$unpaidProcessingDedupe);
    $unpaidProcessingStored=wc_get_order($unpaidProcessingCod->get_id());
    rt(($unpaidProcessingResult['ok']??false)===false&&($unpaidProcessingResult['reason']??'')==='status_not_confirmable'
        &&$processingOrderSnapshot($unpaidProcessingStored)===$unpaidProcessingBefore
        &&$store->orderEventByDedupeKey($unpaidProcessingDedupe)===null,
        'BCC does not confirm processing COD as paid before cash collection');
} finally {
    $unpaidProcessingCod->delete(true);
}
$nonCodOrder->delete(true);
$order->delete(true);

// Runtime capabilities: administrator can access, subscriber cannot.
$reader=get_user_by('login','bcc_runtime_reader');
if(!$reader){$readerId=wp_create_user('bcc_runtime_reader','runtime-reader-local-only','bcc-reader@example.test');$reader=get_user_by('id',$readerId);}
$reader->set_role('subscriber');wp_set_current_user((int)$reader->ID);rt(!current_user_can('manage_woocommerce'),'subscriber denied BCC capability');
wp_set_current_user(1);rt(current_user_can('manage_woocommerce'),'administrator has BCC capability');
rt(class_exists(Metrics::class)&&class_exists(Privacy::class),'metrics and privacy runtime classes');

// Native WordPress privacy exporter/eraser registration and callbacks.
$db->update('contacts',['wp_user_id'=>(int)$reader->ID],['id'=>(int)$contact['id']]);
$exporters=apply_filters('wp_privacy_personal_data_exporters',[]);$erasers=apply_filters('wp_privacy_personal_data_erasers',[]);
rt(isset($exporters['bakata-bcc']['callback'])&&isset($erasers['bakata-bcc']['callback']),'WordPress privacy hooks registered');
$nativeExport=call_user_func($exporters['bakata-bcc']['callback'],'bcc-reader@example.test',1);
rt($nativeExport['done']===true&&count($nativeExport['data'])>=1&&!str_contains(json_encode($nativeExport),'phone_hash'),'native privacy export redacted');
$nativeErase=call_user_func($erasers['bakata-bcc']['callback'],'bcc-reader@example.test',1);
rt($nativeErase['items_removed']===true&&$store->contactById((int)$contact['id'])['bsuid']===null,'native privacy eraser anonymized');

// Retention scheduling, fixed purge columns and observability alert path.
Runtime::schedule();rt(wp_next_scheduled(Runtime::RETENTION_HOOK)!==false&&wp_next_scheduled(Runtime::HEALTH_HOOK)!==false&&wp_next_scheduled(Runtime::INTELLIGENCE_HOOK)!==false&&wp_next_scheduled(Runtime::WORKER_HOOK)!==false,'retention health and Intelligence cron scheduled');
$store->audit('runtime','old.event','fixture','old');$db->exec('UPDATE '.$db->table('audit').' SET at=1 WHERE action=?',['old.event']);
rt((new Privacy($store,$safeConfig))->purge(2)>=1,'retention purge uses valid timestamp columns');
$alertContact=$store->contact('CO.alert'.$suffix,null,'Runtime Alert');$alertOut=$store->enqueue('runtime-alert:'.$suffix,(int)$alertContact['id'],'utility','text',['simulation'=>true],'runtime-alert');$db->update('outbox',['status'=>'failed'],['id'=>(int)$alertOut['id']]);$GLOBALS['bcc_runtime_alert']=null;
add_action('bakata_bcc_alert',static function(array $health):void{$GLOBALS['bcc_runtime_alert']=$health;});Runtime::checkHealth();
rt(is_array($GLOBALS['bcc_runtime_alert'])&&$GLOBALS['bcc_runtime_alert']['failed_outbox']>=1,'observability emits alert');
$db->update('outbox',['status'=>'sent'],['id'=>(int)$alertOut['id']]);

// Full logistics, scheduled marketing and minimized Intelligence paths on MariaDB.
$fullConfig=new Config(['campaigns'=>true,'monthly_budget_minor'=>1000,'marketing_per_contact_days'=>1],static fn(string $n):?string=>$n==='HASH_KEY'?'runtime-key':null);$fullPolicy=new Policy($store,$fullConfig,$clock);$fullContact=$store->contact('CO.full'.$suffix,null,'Runtime Full');$fullPolicy->consent((int)$fullContact['id'],'marketing',true,'runtime_fixture');
foreach([['bcc_order_dispatched','utility'],['bcc_runtime_campaign','marketing']] as [$template,$purpose])$db->insert('templates',['name'=>$template,'language'=>'es_CO','category'=>strtoupper($purpose),'status'=>'APPROVED','purpose'=>$purpose,'synced_at'=>$clock->now()],true);
$logistics=new LogisticsNotifications(new class implements LogisticsGateway{public function lookup(int $orderId):?array{return ['status'=>'dispatched','tracking'=>'RUNTIME-TRACK'];}},$store,$fullConfig);
$logisticsResult=$logistics->enqueue(987654,(int)$fullContact['id'],'dispatched',['carrier'=>'runtime'],'runtime-event-'.$suffix);rt($logisticsResult['created']===true,'runtime logistics utility intent');
$marketing=new Marketing($store,$fullPolicy,$fullConfig,$clock);$campaign=$marketing->createCampaign('Runtime '.$suffix,'bcc_runtime_campaign','es_CO',['contact_ids'=>[(int)$fullContact['id']]],1,$clock->now());$marketing->approve($campaign,1);rt($marketing->expand($campaign)['created']===1,'runtime scheduled consented campaign intent');
$projection=(new IntelligenceProjection(new Metrics($store)))->publish($clock->now()-3600,$clock->now()+1);rt(get_option(IntelligenceProjection::OPTION)['schema']==='bakata-bcc-intelligence-v1'&&!isset($projection['attribution']),'runtime minimized Intelligence publication');
$adminClass=\Bakata\Core\WhatsApp\Admin::class;
rt($adminClass::modePresentation('paused')['label']==='Pausada','paused mode not AI');
rt($adminClass::modePresentation('human')['tone']==='accent','human mode distinct');
rt($adminClass::modePresentation('ai')['label']==='IA','AI configured mode distinct');
rt($adminClass::modePresentation('invalid')['label']==='Desconocido','unknown mode not AI');
echo "BCC extended runtime checks passed.\n";
