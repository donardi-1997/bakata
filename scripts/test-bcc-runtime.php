<?php
// Run inside WordPress: wp eval-file /tmp/test-bcc-runtime.php
if (!defined('ABSPATH')) { echo "BCC runtime test requires WordPress; skipped outside wp eval.\n"; exit(0); }

use Bakata\Core\WhatsApp\{Automations,BudgetGuard,Catalogue,CircuitBreaker,Config,Dispatcher,FixedClock,
    InboundProcessor,IntelligenceProjection,LogisticsGateway,LogisticsNotifications,Marketing,Metrics,Policy,Privacy,Runtime,Shipping,SimulatedSender,Store,WooOrderGateway,WooShop,OrderActions,Words,WorkflowStore,WpdbDb};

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

// What the assistant may tell of the real shop: only what is published, visible and with a price, and exactly what its page says.
$made=[];$https=static fn(mixed $url):mixed=>is_string($url)?preg_replace('#^http://#','https://',$url):$url;foreach(['home_url','post_type_link'] as $hook)add_filter($hook,$https,99);
$item=static function(string $name,array $set,object $p) use(&$made,$suffix):int{$p->set_name($name.' '.$suffix);foreach($set as $k=>$v)$p->{'set_'.$k}($v);$id=$p->save();$made[]=$id;return $id;};
try{
    $plain=$item('Lampara',['regular_price'=>'80000','sale_price'=>'60000','manage_stock'=>true,'stock_quantity'=>7,'short_description'=>'<p>Luz&nbsp;cálida.</p>','description'=>'<b>Batería</b> de 8 horas.'],new WC_Product_Simple());
    $list=$item('Ficha',['regular_price'=>'10000','weight'=>'2','length'=>'20','width'=>'30','height'=>'5','description'=>'<h3>Características</h3><ul><li>Material: acero</li><li>Peso: 2 kg</li></ul><p>Ideal para la cocina</p><p>No incluye pilas.<br>Garantía de 3 meses</p>'],new WC_Product_Simple());
    $brand=new WC_Product_Attribute();$brand->set_name('Marca');$brand->set_options(['Nova']);$brand->set_visible(true);$x=wc_get_product($list);$x->set_attributes([$brand]);$x->save();add_filter('pre_option_woocommerce_weight_unit',$kg=static fn():string=>'kg');add_filter('pre_option_woocommerce_dimension_unit',$cm=static fn():string=>'cm');
    $read=(new WooShop())->product($list)['text'];remove_filter('pre_option_woocommerce_weight_unit',$kg);remove_filter('pre_option_woocommerce_dimension_unit',$cm);wp_delete_post($list,true);
    rt($read==='Características. Material: acero. Peso: 2 kg. Ideal para la cocina. No incluye pilas. Garantía de 3 meses. Dimensiones: 20 × 30 × 5 cm. Marca: Nova.','shop: a page with lists is read sentence by sentence, with its attributes: '.$read);
    $hidden=[$item('Borrador',['regular_price'=>'1','status'=>'draft'],new WC_Product_Simple()),$item('Oculto',['regular_price'=>'1','catalog_visibility'=>'hidden'],new WC_Product_Simple()),$item('Privado',['regular_price'=>'1','status'=>'private'],new WC_Product_Simple()),$item('Sin precio',[],new WC_Product_Simple()),$item('Con clave',['regular_price'=>'1','post_password'=>'x','description'=>'Secreto'],new WC_Product_Simple())];
    $colour=new WC_Product_Attribute();$colour->set_name('Color');$colour->set_options(['Azul Rey','Rojo']);$colour->set_variation(true);$size=new WC_Product_Attribute();$size->set_name('Talla');$size->set_options(['S','M']);$size->set_variation(true);
    $bed=$item('Cama',['attributes'=>[$colour,$size]],new WC_Product_Variable());$var=[];
    foreach([[['color'=>'Azul Rey','talla'=>'S'],['regular_price'=>'90000','sale_price'=>'70000','manage_stock'=>true,'stock_quantity'=>3]],[['color'=>'Rojo','talla'=>'S'],['regular_price'=>'75000','stock_status'=>'outofstock']],[['color'=>'','talla'=>'M'],['regular_price'=>'99000']],[['color'=>'','talla'=>'S'],['regular_price'=>'10000']]] as [$options,$set])$var[]=$item('Cama',['parent_id'=>$bed,'attributes'=>$options]+$set,new WC_Product_Variation());
    WC_Product_Variable::sync($bed);WooShop::forget();$shop=new WooShop();$mine=array_values(array_filter($shop->index(),static fn(array $p):bool=>str_contains($p['name'],$suffix)));
    rt(array_column($mine,'id')===[$bed,$plain]||array_column($mine,'id')===[$plain,$bed],'shop: drafts, hidden, private, locked and priceless products are not known');
    WooShop::forget();add_filter('woocommerce_product_object_query_args',$small=static fn(array $a):array=>['limit'=>1]+$a);$paged=(new WooShop())->index();remove_filter('woocommerce_product_object_query_args',$small);WooShop::forget();$oldest=$paged[count($paged)-1];$found=new Catalogue($paged);$at=array_keys(array_reduce(Words::content(Words::plain($oldest['name'])),static fn(?array $both,string $w):array=>$both===null?$found->hits($w,false):array_intersect_key($both,$found->hits($w,false))));
    rt(array_column($paged,'id')===array_column($shop->index(),'id')&&array_intersect([$plain,$bed],array_column($paged,'id'))!==[]&&count(array_intersect([$plain,$bed],array_column($paged,'id')))===2&&in_array(count($paged)-1,$at,true),'shop: a big one is read page by page and its oldest product is found by its name: '.$oldest['name']);
    add_filter('woocommerce_product_object_query',$none=static fn():array=>[]);$empty=(new WooShop())->index();remove_filter('woocommerce_product_object_query',$none);rt($empty===[]&&(new WooShop())->index()!==[],'shop: a query that failed is not remembered');
    foreach($hidden as $id)rt($shop->product($id)===null&&$shop->buyLink([$id=>1])==='','shop: nor asked by their number');
    $x=$shop->product($plain);rt($x['min']===6000000&&$x['before']===8000000&&$x['stock']===7&&$x['in_stock']&&$x['text']==='Luz cálida. Batería de 8 horas.'&&str_starts_with($x['url'],'https://'),'shop: price on sale, stock and plain text');
    $b=$shop->product($bed);$rows=array_map(static fn(array $v):array=>[$v['options']['Color'],$v['options']['Talla'],$v['price'],$v['in_stock'],$v['stock']],$b['variants']);
    rt($rows===[['Azul Rey','S',7000000,true,3],['Rojo','S',7500000,false,null],['Azul Rey','M',9900000,true,null],['Rojo','M',9900000,true,null]],'shop: each option with its price and stock, and "any" colour is every colour: '.json_encode($rows));
    rt($b['min']===7000000&&$b['max']===9900000&&$b['before']===9000000&&$b['in_stock'],'shop: the previous price is the one of the cheapest option');
    rt(str_ends_with($shop->buyLink([$plain=>2,$var[0]=>1]),'/checkout-link/?products='.$plain.':2,'.$var[0].':1')&&$shop->buyLink([$var[1]=>1])===''&&$shop->buyLink([$var[2]=>1])===''&&$shop->buyLink([$bed=>1])===''&&$shop->buyLink([$plain=>7])!==''&&$shop->buyLink([$plain=>8])==='','shop: a link to pay, never for what is sold out, has a colour to choose or is more than there is');
    // 420 choices behind one variation of any colour and any size: the next one never wins, not even for the last choice, and one without a price hides nothing.
    $axes=[];foreach(['Color'=>21,'Talla'=>20] as $axis=>$many){$a=new WC_Product_Attribute();$a->set_name($axis);$a->set_options(array_map(static fn(int $i):string=>$axis.' '.$i,range(1,$many)));$a->set_variation(true);$axes[]=$a;}
    $wide=$item('Muchas',['attributes'=>$axes],new WC_Product_Variable());foreach([[['color'=>'','talla'=>''],''],[['color'=>'','talla'=>''],'50000'],[['color'=>'Color 21','talla'=>'Talla 20'],'10000']] as $i=>[$options,$price])$item('Muchas',['parent_id'=>$wide,'attributes'=>$options,'regular_price'=>$price,'manage_stock'=>true,'stock_quantity'=>4+$i],new WC_Product_Variation());
    WC_Product_Variable::sync($wide);$w=$shop->product($wide);rt(count($w['variants'])===420&&$w['min']===5000000&&$w['max']===5000000&&array_unique(array_column($w['variants'],'stock'))===[5]&&$w['variants'][419]['in_stock'],'shop: every choice of a wide product, at the price and with the stock the shop would sell');
    $gift=$item('Regalo',['attributes'=>$axes],new WC_Product_Variable());foreach([[['color'=>'Color 1','talla'=>''],'0'],[['color'=>'','talla'=>''],'50000']] as [$options,$price])$item('Regalo',['parent_id'=>$gift,'attributes'=>$options,'regular_price'=>$price],new WC_Product_Variation());
    WC_Product_Variable::sync($gift);$g=$shop->product($gift);rt($g===null||array_filter($g['variants'],static fn(array $v):bool=>$v['options']['Color']==='Color 1')===[],'shop: a choice that the shop gives away is not told at the price of another one');
    $both=$item('Juntas',['attributes'=>[$colour],'manage_stock'=>true,'stock_quantity'=>3],new WC_Product_Variable());$two=[];foreach(['Azul Rey','Rojo'] as $c)$two[]=$item('Juntas',['parent_id'=>$both,'attributes'=>['color'=>$c],'regular_price'=>'5000'],new WC_Product_Variation());WC_Product_Variable::sync($both);
    rt($shop->buyLink([$two[0]=>1,$two[1]=>2])!==''&&$shop->buyLink([$two[0]=>2,$two[1]=>2])==='','shop: two options that share the same units');
    $changed=wc_get_product($plain);$changed->set_status('draft');$changed->save();$after=new WooShop();rt($after->product($plain)===null&&!in_array($plain,array_column($after->index(),'id'),true),'shop: a product that is withdrawn is forgotten at once');
    // The guide that Dropi leaves in the order, and the ways of writing the same phone number.
    foreach([['300 123 4567','shipping_guide','240012345678','240012345678',true],['+57 3001234567','_tracking_number','TRK-9','TRK-9',true],['3001234567','shipping_guide','https://x.test/guia.pdf',null,true],['3001234567','','',null,false]] as [$phone,$key,$value,$told,$sent]){
        $o=wc_create_order(['status'=>'processing']);$made[]=$o->get_id();$o->set_billing_phone($phone);$o->set_billing_email('guia@example.test');$o->set_shipping_last_name('Ríos');if($key!=='')$o->update_meta_data($key,$value);$o->save();
        $person=$store->contact('CO.guide'.$o->get_id(),null,'Guía');$view=(new OrderActions(new WooOrderGateway(),$store,$safeConfig))->summaryAuthorized($o->get_id(),$person,['email'=>'guia@example.test','last_name'=>'Rios']);
        rt($view['ok']&&$view['order']['tracking']===$told&&$view['order']['dispatched']===$sent,'order: guide '.json_encode([$key,$value]));
    }
    $last=array_slice($made,-4);$old=wc_get_order($last[3]);$old->set_date_created(time()-90*86400);$old->save();$found=array_values(array_intersect($shop->ordersOf('573001234567'),$last));
    rt(end($found)===$last[3]&&count($found)===4&&$shop->ordersOf('573009999999')===[],'order: found by the phone, however it was written');
}finally{foreach(array_reverse($made) as $id){$o=wc_get_order($id);if($o)$o->delete(true);else wp_delete_post($id,true);}foreach(['home_url','post_type_link'] as $hook)remove_filter($hook,$https,99);WooShop::forget();}

// The box "Envío" of an order, and what it tells the customer. Dropify 4.7.3 never writes the guide back.
$live=new Store($db,new \Bakata\Core\WhatsApp\SystemClock(),Config::fromWordPress());$flows=new WorkflowStore($live);$phone='57300'.random_int(1000000,9999999);$buyer=$live->contact(null,$phone,'Laura Méndez');
$flow=$flows->save(null,'Envío '.$suffix,['version'=>1,'nodes'=>[['id'=>'a','type'=>'trigger.shipping','x'=>0,'y'=>0,'config'=>['stage'=>'guide']],['id'=>'b','type'=>'action.tag','x'=>200,'y'=>0,'config'=>['operation'=>'add','tag'=>'con-guia']]],'edges'=>[['from'=>'a','out'=>'main','to'=>'b']]],'t',1);
rt($flows->setActive($flow,true,'t')===[],'shipping automation on');$runs=static fn():array=>array_map(static fn(array $r):array=>Store::decode((string)$r['context']),$db->all('SELECT context FROM '.$db->table('workflow_runs').' WHERE workflow_id=? ORDER BY id',[$flow]));
$o=wc_create_order(['status'=>'processing']);$o->set_billing_phone($phone);$o->set_total('94900');$o->save();$box=static function(array $fields,?string $nonce=null) use($o):void{$_POST=['bakata_shipping_nonce'=>$nonce??wp_create_nonce('bakata_shipping')]+array_combine(array_map(static fn(string $k):string=>'bakata_shipping_'.$k,array_keys($fields)),$fields);do_action('woocommerce_process_shop_order_meta',$o->get_id(),$o);$_POST=[];};
$now=static fn():array=>Shipping::of(wc_get_order($o->get_id()));remove_all_actions('woocommerce_process_shop_order_meta');Shipping::register();
try{
    $box(['guide'=>'240012345678','carrier'=>'Envía','stage'=>''],'otro');rt($now()['guide']==='','shipping box: an expired form writes nothing');
    wp_set_current_user((int)$reader->ID);$box(['guide'=>'240012345678','carrier'=>'Envía','stage'=>'']);rt($now()['guide']===''&&$runs()===[],'shipping box: nor who cannot manage the shop');wp_set_current_user(1);
    $box(['guide'=>' 240012345678 ','carrier'=>'<b>Envía</b>','stage'=>'']);rt($now()===['guide'=>'240012345678','carrier'=>'Envía','stage'=>'guide','dispatched'=>true],'shipping box: the guide is the first stage');
    rt(count($runs())===1&&$runs()[0]['guide']==='240012345678'&&$runs()[0]['carrier']==='Envía'&&$runs()[0]['order_id']===$o->get_id()&&$runs()[0]['order_total_minor']===9490000,'shipping: the automation starts with the data of the order: '.json_encode($runs()));
    $box(['guide'=>'240012345678','carrier'=>'Envía','stage'=>'guide']);$again=wc_get_order($o->get_id());$again->set_customer_note('x');$again->save();rt(count($runs())===1,'shipping: saving the order again tells nobody');
    $box(['guide'=>'240012345678','carrier'=>'Envía','stage'=>'']);rt($now()['stage']===''&&$now()['guide']==='240012345678'&&count($runs())===1,'shipping box: back to not sent stays not sent, and nobody is told');
    $box(['guide'=>'240012345678','carrier'=>'Envía','stage'=>'guide']);rt($now()['stage']==='guide'&&count($runs())===2,'shipping box: and it can leave again');
    ob_start();Shipping::fields(wc_get_order($o->get_id()));$html=(string)ob_get_clean();rt(str_contains($html,'value="240012345678"')&&str_contains($html,'<option value="guide" selected')&&substr_count($html,'<label for=')===3,'shipping box: shows what is written');
    $request=new WP_REST_Request('PUT','/wc/v3/orders/'.$o->get_id());$request->set_body_params(['meta_data'=>[['key'=>Shipping::STAGE,'value'=>'transit']]]);rt(rest_get_server()->dispatch($request)->get_status()===200&&$now()['stage']==='transit'&&count($runs())===2,'shipping: the shop API moves it, and another stage starts nothing here');
    $request->set_body_params(['meta_data'=>[['key'=>Shipping::STAGE,'value'=>'guide']]]);rest_get_server()->dispatch($request);rt(count($runs())===3,'shipping: any tool that writes in the order starts the automation');
    $request->set_body_params(['meta_data'=>[['key'=>Shipping::STAGE,'value'=>'transit']]]);rest_get_server()->dispatch($request);update_option(Config::KILL_OPTION,'1');$request->set_body_params(['meta_data'=>[['key'=>Shipping::STAGE,'value'=>'guide']]]);rest_get_server()->dispatch($request);$stopped=count($runs());delete_option(Config::KILL_OPTION);wc_get_order($o->get_id())->save();
    rt($stopped===3&&count($runs())===4,'shipping: what happens while everything is stopped is told afterwards: '.$stopped.' '.count($runs()));
    $old=wc_get_order($o->get_id());foreach([Shipping::GUIDE,Shipping::STAGE] as $k)$old->delete_meta_data($k);$old->update_meta_data('_tracking_number','TRK-9');$old->save();$legacy=$now()['guide'];$box(['guide'=>'','carrier'=>'','stage'=>'']);
    rt($legacy==='TRK-9'&&$now()===['guide'=>'','carrier'=>'','stage'=>'','dispatched'=>false]&&(new WooOrderGateway())->get($o->get_id())['tracking']==='','shipping box: a guide of another tool can be removed too');
    $meta=static fn(string $k):string=>(string)wc_get_order($o->get_id())->get_meta($k);$write=static function(array $all) use($o):void{$x=wc_get_order($o->get_id());foreach($all as $k=>$v)$v===null?$x->delete_meta_data($k):$x->update_meta_data($k,$v);$x->save();};
    $write([Shipping::GUIDE=>'240012345678','_tracking_number'=>'TRK-9',Shipping::STAGE=>null]);$box(['guide'=>'240099999999','carrier'=>'','stage'=>'guide']);rt($meta(Shipping::GUIDE)==='240099999999'&&$meta('_tracking_number')==='TRK-9'&&$meta(Shipping::STAGE)==='','shipping box: writes only what was changed in it, and where it was read from');
    $write([Shipping::GUIDE=>'https://x.test/guia.pdf','_tracking_number'=>'TRK-9']);$box(['guide'=>'','carrier'=>'','stage'=>'']);rt($meta(Shipping::GUIDE)==='https://x.test/guia.pdf'&&$meta('_tracking_number')==='','shipping box: a document that it does not show stays');
    $write([Shipping::GUIDE=>'240011111111','_tracking_number'=>null,Shipping::STAGE=>'transit']);$_POST=['bakata_shipping_nonce'=>wp_create_nonce('bakata_shipping'),'bakata_shipping_guide'=>'240011111111','bakata_shipping_carrier'=>'','bakata_shipping_stage'=>'transit','bakata_shipping_shown_guide'=>'240011111111','bakata_shipping_shown_carrier'=>'','bakata_shipping_shown_stage'=>'transit'];$write([Shipping::GUIDE=>'240022222222']);do_action('woocommerce_process_shop_order_meta',$o->get_id(),$o);$_POST=[];rt($meta(Shipping::GUIDE)==='240022222222','shipping box: a form opened before another tool wrote does not put the old guide back');
    $write([Shipping::STAGE=>null]);$before=count($runs());$write([Shipping::GUIDE=>'240055555555']);rt(count($runs())===$before+1&&$runs()[$before]['guide']==='240055555555','shipping: a link becomes a number, and then it is told');
}finally{$_POST=[];$o->delete(true);$flows->setActive($flow,false,'t');$db->exec('DELETE FROM '.$db->table('workflow_runs').' WHERE workflow_id=?',[$flow]);$db->exec('DELETE FROM '.$db->table('workflows').' WHERE id=?',[$flow]);(new Privacy($live,Config::fromWordPress()))->eraseContact((int)$buyer['id'],'runtime');}

// A chat that starts to wait for a person: one e-mail that says why, also when the address of the site is of nobody.
$mail=[];$catch=static function($sent,array $atts) use(&$mail){$mail[]=$atts;return true;};add_filter('pre_wp_mail',$catch,10,2);$site=get_option('admin_email');
do_action('bakata_bcc_handoff',(int)$conversation['id'],'complaint');add_filter('pre_option_admin_email',$nobody=static fn():string=>'nadie@example.test');do_action('bakata_bcc_handoff',(int)$conversation['id'],'delivery_problem');remove_filter('pre_option_admin_email',$nobody);remove_filter('pre_wp_mail',$catch,10);
$lost=static fn():int=>(int)$db->one('SELECT COUNT(*) n FROM '.$db->table('audit').' WHERE action=? AND object_id=?',['handoff.notice_failed',(string)$conversation['id']])['n'];$before=$lost();add_filter('pre_wp_mail',$down=static fn():bool=>false);do_action('bakata_bcc_handoff',(int)$conversation['id'],'complaint');remove_filter('pre_wp_mail',$down);rt($before===0&&$lost()===1,'hand-off: an e-mail that could not leave is recorded, and one that left is not');
rt(count($mail)===2&&$mail[0]['to']===$site&&is_email($mail[1]['to'])&&str_contains($mail[0]['message'],'tiene un reclamo')&&str_contains($mail[1]['message'],'tiene un problema con la entrega')&&str_contains($mail[0]['message'],'conversation_id='.(int)$conversation['id']),'the team is told why a chat waits: '.count($mail));
echo "BCC extended runtime checks passed.\n";
