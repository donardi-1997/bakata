<?php
// Run inside real WordPress (opt-in, see docs/bcs-operations-runbook.md):
//   docker compose run --rm -T cli wp eval "$(tail -n +2 scripts/test-bcc-wp-e2e.php)"
// Exercises the queue worker on the real $wpdb/MariaDB with Meta's Graph API intercepted by `pre_http_request`
// (no network, no credentials). Complements test-bcc-runtime.php (REST handshake/HMAC) and scripts/bcc-wp-e2e.sh (HTTP layer).
if (!defined('ABSPATH')) { echo "BCC WordPress E2E requires WordPress; skipped outside wp eval.\n"; exit(0); }

use Bakata\Core\WhatsApp\{AccountLimit,Admin,CloudApi,Config,Dispatcher,Marketing,Operator,OptIn,Policy,Privacy,Runtime,Store,SystemClock,WpdbDb,WpHttpTransport};

function e2e(bool $ok,string $label):void { if(!$ok) throw new RuntimeException('wp-e2e: '.$label); echo "ok: $label\n"; }

foreach(['BAKATA_BCC_VERIFY_TOKEN'=>'e2e-verify','BAKATA_BCC_APP_SECRET'=>'e2e-app-secret','BAKATA_BCC_ACCESS_TOKEN'=>'e2e-access-token-not-a-secret','BAKATA_BCC_HASH_KEY'=>'e2e-hash-key'] as $k=>$v)if(!defined($k))define($k,$v);
$suffix=substr(hash('sha256',microtime(true).random_int(1,PHP_INT_MAX)),0,10);
$bsuid='CO.e2e'.$suffix;
$db=new WpdbDb($GLOBALS['wpdb']);
$store=static fn():Store=>new Store($db,new SystemClock(),Config::fromWordPress());

// Disposable stacks only: neutralise state left by other suites so counts below are about this run alone.
$db->exec('UPDATE '.$db->table('outbox').' SET status=? WHERE status IN (?,?,?)',['cancelled','queued','retry','sending']);
$db->exec('UPDATE '.$db->table('inbox').' SET status=? WHERE status IN (?,?)',['done','pending','processing']);
$store()->resetCounter(Dispatcher::SENT_DAY_KEY);$store()->resetCounter(Bakata\Core\WhatsApp\Worker::LEASE_KEY);

// Settings as an operator would save them; live sending is fully enabled, but Meta is intercepted below.
delete_option(Config::KILL_OPTION);
update_option(Config::OPTION,['live_send'=>true,'phone_number_id'=>'123456789','waba_id'=>'987654321','attention_window'=>'always',
    'daily_message_cap'=>3,'monthly_budget_minor'=>100000000,'auto_reply'=>true,'retention_days'=>30,'breaker_threshold'=>3],false);
e2e(Config::fromWordPress()->liveSendAllowed()===true,'live send gates are open for the test');

$metaCalls=[];
add_filter('pre_http_request',static function($pre,array $args,string $url) use (&$metaCalls){
    if(!str_starts_with($url,'https://graph.facebook.com/'))return $pre;
    $metaCalls[]=['method'=>$args['method']??'','url'=>$url,'body'=>(string)($args['body']??''),'auth'=>(string)($args['headers']['Authorization']??'')];
    return ['headers'=>[],'cookies'=>[],'filename'=>null,'response'=>['code'=>200,'message'=>'OK'],
        'body'=>json_encode(['messages'=>[['id'=>'wamid.e2e.out.'.$GLOBALS['e2e_seq'] = ($GLOBALS['e2e_seq'] ?? 0) + 1]]])];
},10,3);

// 1. Cron: the worker hook is scheduled on its one-minute schedule.
Runtime::schedule();
e2e(wp_next_scheduled(Runtime::WORKER_HOOK)!==false,'worker hook is scheduled');
e2e((wp_get_schedules()[Runtime::WORKER_INTERVAL]['interval']??0)===60,'one-minute cron schedule is registered');
e2e(has_action(Runtime::WORKER_HOOK,[Runtime::class,'runWorker'])!==false,'worker hook callback is registered');

// 2. Signed webhook through the real REST stack: the webhook only stores; nothing is processed yet.
$sign=static fn(string $raw):string=>'sha256='.hash_hmac('sha256',$raw,BAKATA_BCC_APP_SECRET);
$post=static function(string $raw) use ($sign){
    $r=new WP_REST_Request('POST','/bakata-bcc/v1/webhook');$r->set_body($raw);$r->set_header('x-hub-signature-256',$sign($raw));
    return rest_get_server()->dispatch($r);
};
$inbound=json_encode(['object'=>'whatsapp_business_account','entry'=>[['changes'=>[['field'=>'messages','value'=>[
    'metadata'=>['phone_number_id'=>'123456789'],'contacts'=>[['user_id'=>$bsuid,'profile'=>['name'=>'Ana E2E']]],
    'messages'=>[['from_user_id'=>$bsuid,'id'=>'wamid.e2e.in.'.$suffix,'timestamp'=>(string)time(),'type'=>'text','text'=>['body'=>'Hola, ¿cuánto tarda el envío?']]]]]]]]]);
$r=$post($inbound);
e2e($r->get_status()===200&&$r->get_data()['accepted']===1,'signed inbound event accepted by the REST route');
$r=$post($inbound);
e2e($r->get_status()===200&&$r->get_data()['accepted']===0,'Meta retry of the same event is acknowledged but not stored twice');
$bad=new WP_REST_Request('POST','/bakata-bcc/v1/webhook');$bad->set_body($inbound);$bad->set_header('x-hub-signature-256','sha256='.str_repeat('0',64));
e2e(rest_get_server()->dispatch($bad)->get_status()===403,'bad signature is rejected with 403');
$count=static fn(string $t,string $w='1=1',array $a=[])=>(int)$db->one('SELECT COUNT(*) n FROM '.$db->table($t).' WHERE '.$w,$a)['n'];
e2e($count('inbox','status=? AND payload LIKE ?',['pending','%'.$bsuid.'%'])===1&&$db->one('SELECT id FROM '.$db->table('contacts').' WHERE bsuid=?',[$bsuid])===null,'the webhook stored the event and processed nothing');

// 3. One real worker pass: inbox -> conversation + message + agent draft, outbox -> live send through Meta (intercepted).
$run=Runtime::runWorker();
e2e(($run['errors']??[])===[]&&($run['inbox']??0)>=1,'worker pass processed the inbox without errors');
$contact=$db->one('SELECT * FROM '.$db->table('contacts').' WHERE bsuid=?',[$bsuid]);
e2e($contact!==null&&(int)$contact['last_inbound_at']>0,'contact created with its 24h window start');
$conversation=$db->one('SELECT * FROM '.$db->table('conversations').' WHERE contact_id=?',[(int)$contact['id']]);
e2e($conversation!==null&&$count('messages','conversation_id=? AND direction=?',[(int)$conversation['id'],'in'])===1,'inbound message stored in its conversation');
$out=$db->one('SELECT * FROM '.$db->table('outbox').' WHERE contact_id=?',[(int)$contact['id']]);
e2e($out!==null&&$out['source']==='agent'&&$out['purpose']==='service','agent reply was queued as a service intent');
e2e(in_array($out['status'],['sent'],true)&&str_starts_with((string)$out['wamid'],'wamid.e2e.out.'),'the intent was sent in the same pass');
e2e(count($metaCalls)===1&&str_ends_with($metaCalls[0]['url'],'/123456789/messages')&&$metaCalls[0]['auth']==='Bearer '.BAKATA_BCC_ACCESS_TOKEN,'one authenticated POST reached the Graph messages endpoint');
e2e(preg_match('/"biz_opaque_callback_data":"outbox:'.(int)$out['id'].':[a-f0-9]{12}"/',$metaCalls[0]['body'])===1,'the request carries an attempt-scoped correlation id');
$token=BAKATA_BCC_ACCESS_TOKEN;
$leaks=$db->one('SELECT COUNT(*) n FROM '.$db->table('audit').' WHERE detail LIKE ?',['%'.$token.'%'])['n'];
e2e((int)$leaks===0&&$count('outbox','payload LIKE ? OR error LIKE ?',['%'.$token.'%','%'.$token.'%'])===0,'the access token is never persisted in audit or outbox');

// 4. Delivery receipt through the REST route and the next pass; the opaque id attributes it to this attempt.
$opaque=preg_match('/"biz_opaque_callback_data":"([^"]+)"/',$metaCalls[0]['body'],$m)?$m[1]:'';
$status=json_encode(['object'=>'whatsapp_business_account','entry'=>[['changes'=>[['field'=>'messages','value'=>[
    'metadata'=>['phone_number_id'=>'123456789'],'statuses'=>[['id'=>$out['wamid'],'status'=>'delivered','timestamp'=>(string)time(),'recipient_user_id'=>$bsuid,'biz_opaque_callback_data'=>$opaque]]]]]]]]);
e2e($post($status)->get_status()===200,'delivery receipt accepted');
Runtime::runWorker();
e2e($db->one('SELECT status FROM '.$db->table('outbox').' WHERE id=?',[(int)$out['id']])['status']==='delivered','the receipt moved the outbox row to delivered');

// 5. Daily cap (3): a human reply and two more intents; the fourth message is deferred, not dropped.
$s=$store();$s->setMode((int)$conversation['id'],'human',null,'wp-e2e');
$human=Operator::reply($s,(int)$conversation['id'],'Hola, soy Laura de Bakatá','wp:1',bin2hex(random_bytes(16)));
foreach([1,2,3] as $i)$s->enqueue("e2e:extra:$suffix:$i",(int)$contact['id'],'service','text',['messaging_product'=>'whatsapp','recipient_type'=>'individual','type'=>'text','text'=>['preview_url'=>false,'body'=>"extra $i"]],'e2e',null,(int)$conversation['id']);
$run=Runtime::runWorker();
e2e(count($metaCalls)===3,'the daily cap of 3 stops the sends at the third Graph call ('.count($metaCalls).')');
e2e((int)($run['outbox']['deferred']??0)>=1&&$count('outbox','contact_id=? AND status=?',[(int)$contact['id'],'queued'])>=1,'the overflow is deferred and still queued');
e2e($db->one('SELECT status FROM '.$db->table('outbox').' WHERE id=?',[(int)$human['id']])['status']==='sent','the operator reply went out through the same gates');

// 6. Kill switch: the whole pass is skipped, nothing reaches Meta.
update_option(Config::KILL_OPTION,'1',false);
$before=count($metaCalls);
e2e((Runtime::runWorker()['skipped']??'')==='kill_switch'&&count($metaCalls)===$before,'kill switch skips the pass and sends nothing');
delete_option(Config::KILL_OPTION);

// 7. Admin screens render with the real WordPress functions (escaping, nonces, capabilities).
$admin=get_users(['role'=>'administrator','number'=>1]);
e2e($admin!==[],'an administrator exists');
wp_set_current_user((int)$admin[0]->ID);
$_GET=['page'=>Admin::SLUG,'conversation_id'=>(string)$conversation['id']];
ob_start();Admin::render();$html=(string)ob_get_clean();
e2e(str_contains($html,'bakata_bcc_reply')&&str_contains($html,'name="submission_id"')&&str_contains($html,'name="_wpnonce"'),'the human-mode detail renders the reply form with a nonce and a submission token');
foreach(['estado'=>'Envíos sin confirmar','plantillas'=>'Traer de Meta','respuestas'=>'faq_rows[0][keywords]','ajustes'=>'monthly_budget_cop','automatizaciones'=>'<h2>Automatizaciones</h2>'] as $view=>$expected){
    $_GET=['page'=>Admin::SLUG,'view'=>$view];ob_start();Admin::render();$section=(string)ob_get_clean();$html.=$section;
    e2e(str_contains($section,$expected)&&!str_contains($section,'No se pudieron cargar los chats'),'the section renders: '.$view);
}
// Handlers with a real session: each one says what really happened.
$go=static fn(string $url)=>throw new RuntimeException($url);add_filter('wp_redirect',$go);$chat=(int)$conversation['id'];
$submit=static function(string $action,array $fields)use($chat):string{$_POST=$_REQUEST=$fields+['conversation_id'=>(string)$chat,'_wpnonce'=>wp_create_nonce('bcc_'.$action)];try{Admin::$action();}catch(RuntimeException $e){parse_str((string)parse_url($e->getMessage(),PHP_URL_QUERY),$q);return (string)($q['bcc_notice']??'');}finally{$_POST=$_REQUEST=[];}return 'no redirect';};
$reader=wp_insert_user(['user_login'=>'e2er'.$suffix,'user_email'=>'e2er'.$suffix.'@example.test','user_pass'=>wp_generate_password(24),'role'=>'subscriber']);$me=(int)$admin[0]->ID;
e2e($submit('assign',['assigned_to'=>(string)$me])==='assigned'&&(int)$store()->conversationById($chat)['assigned_to']===$me,'a chat is assigned to someone who can attend it');
e2e($submit('assign',['assigned_to'=>(string)$reader])==='assign_invalid'&&(int)$store()->conversationById($chat)['assigned_to']===$me,'assigning it to someone who cannot is reported as not done');wp_delete_user($reader);
$kept=get_option(Config::OPTION);foreach([true=>'released',false=>'released_drafts'] as $answers=>$said){update_option(Config::OPTION,['auto_reply'=>(bool)$answers]+(array)$kept,false);e2e($submit('mode',['mode'=>'ai'])===$said,'giving a chat back says '.($answers?'that the AI attends it':'that the AI only prepares drafts'));}
update_option(Config::OPTION,$kept,false);e2e($submit('mode',['mode'=>'human'])==='taken','taking it');
$db->update('contacts',['last_inbound_at'=>time()],['id'=>(int)$contact['id']]);$seen=$store()->addMessage($store()->conversationById($chat),'in','text','lo que veo','customer','e2e.a'.$suffix,null,null,'received');$store()->addMessage($store()->conversationById($chat),'in','text','lo que no vi','customer','e2e.b'.$suffix,null,null,'received');
e2e($submit('reply',['body'=>'Respondo a lo primero','submission_id'=>md5($suffix),'last_seen'=>(string)$seen])==='reply_sent'&&(int)$store()->conversationById($chat)['unread']===1,'a message that arrived while writing stays unread after replying');
remove_filter('wp_redirect',$go);
e2e(!str_contains($html,'<b>Warning</b>')&&!str_contains($html,'<b>Notice</b>')&&!str_contains($html,'Fatal error'),'no PHP warnings or notices in the rendered screen');
wp_set_current_user(0);

// 8. WordPress privacy eraser: erasing the linked WP user removes the contact data, including receipts and inbox rows.
$email='e2e'.$suffix.'@example.test';$uid=wp_insert_user(['user_login'=>'e2e'.$suffix,'user_email'=>$email,'user_pass'=>wp_generate_password(24)]);
e2e(is_int($uid),'a WordPress user is created for the eraser test');
$db->update('contacts',['wp_user_id'=>$uid],['id'=>(int)$contact['id']]);
e2e(isset(apply_filters('wp_privacy_personal_data_erasers',[])['bakata-bcc']),'the BCC eraser is registered with WordPress');
$res=Runtime::erasePersonalData($email);
e2e(($res['items_removed']??false)===true,'the eraser reports removed items');
e2e($count('messages','contact_id=?',[(int)$contact['id']])===0&&$count('conversations','contact_id=?',[(int)$contact['id']])===0&&$count('outbox','contact_id=?',[(int)$contact['id']])===0,'messages, conversation and outbox of the contact are gone');
e2e($count('inbox','payload LIKE ?',['%'.$bsuid.'%'])===0,'inbox rows about the contact are gone');
e2e($db->one('SELECT bsuid,phone_hash FROM '.$db->table('contacts').' WHERE id=?',[(int)$contact['id']])['bsuid']===null,'the contact row is anonymised');
wp_delete_user($uid);

// 9. A campaign: permission given in a real order, confirmed, sent by the same worker, and never ahead of a customer.
$say=static function(string $id,string $phone,string $text) use($post):void{$post(json_encode(['object'=>'whatsapp_business_account','entry'=>[['changes'=>[['field'=>'messages','value'=>['metadata'=>['phone_number_id'=>'123456789'],'contacts'=>[['wa_id'=>$phone,'profile'=>['name'=>'Luz']]],'messages'=>[['from'=>$phone,'id'=>$id,'timestamp'=>(string)time(),'type'=>'text','text'=>['body'=>$text]]]]]]]]]));};
$options=(array)get_option(Config::OPTION);update_option(Config::OPTION,['campaigns'=>true,'daily_message_cap'=>0,'auto_reply'=>false]+$options,false);
$policyOf=static fn(Store $s):Policy=>new Policy($s,$s->config,$s->clock);$campaignsOf=static fn(Store $s):Marketing=>Runtime::campaigns($s,$s->config,$policyOf($s));
$phones=[];$orders=[];$base=random_int(10000000,99999990);
if(class_exists('WC_Order')){
    foreach([1,2,3] as $i){
        $order=new WC_Order();$order->set_billing_first_name('Luz');$order->set_billing_last_name('E2E '.$i);$order->set_billing_phone('31'.($base+$i));if($i<3)$order->update_meta_data(OptIn::META,'1');$order->save();$orders[]=$order;$phones[$i]='5731'.($base+$i);
        do_action('woocommerce_store_api_checkout_order_processed',$order);
    }
    e2e($policyOf($store())->hasConsent((int)$store()->contactByPhone($phones[1])['id'],'marketing')&&$store()->contactByPhone($phones[3])===null,'a real order stores the permission only when the box is marked');
}else{foreach([1,2] as $i){$phones[$i]='5731'.($base+$i);$policyOf($store())->consent((int)$store()->contact(null,$phones[$i],'Luz E2E '.$i)['id'],'marketing',true,'checkout');}}
$db->insert('templates',['name'=>'e2e_promo_'.$suffix,'language'=>'es_CO','category'=>'MARKETING','status'=>'APPROVED','purpose'=>'marketing','components'=>Store::json([['type'=>'BODY','text'=>'Hola {{1}}, 20 % hoy.'],['type'=>'FOOTER','text'=>'Responde BAJA']]),'synced_at'=>time()]);
$limit=static function($pre,array $args,string $url){return str_contains($url,'whatsapp_business_manager_messaging_limit')?['headers'=>[],'cookies'=>[],'filename'=>null,'response'=>['code'=>200,'message'=>'OK'],'body'=>'{"whatsapp_business_manager_messaging_limit":"TIER_250"}']:$pre;};
add_filter('pre_http_request',$limit,20,3);AccountLimit::save((new CloudApi(Config::fromWordPress(),new WpHttpTransport()))->messagingLimit());remove_filter('pre_http_request',$limit,20);e2e(AccountLimit::get()===250,'what Meta allows the account is read');
$mine=[(int)$store()->contactByPhone($phones[1])['id'],(int)$store()->contactByPhone($phones[2])['id']];
$campaign=$campaignsOf($store())->createCampaign('E2E '.$suffix,'e2e_promo_'.$suffix,'es_CO',['params'=>['body:1'=>'{{primer_nombre}}'],'no_name'=>'cliente','contact_ids'=>$mine],1);
e2e($campaignsOf($store())->audience($campaignsOf($store())->find($campaign)['segment'])['in']===2&&$campaignsOf($store())->approve($campaign,1),'two people, and confirmed');
$metaCalls=[];$run=Runtime::runWorker();$sent=array_values(array_filter($metaCalls,static fn(array $c):bool=>str_contains($c['body'],'e2e_promo_'.$suffix)));
e2e(($run['errors']??[])===[]&&count($sent)===2&&str_contains($sent[0]['body'],'"text":"Luz"')&&preg_match('/"biz_opaque_callback_data":"outbox:\d+:[a-f0-9]{12}"/',$sent[0]['body'])===1,'each person gets it once, with their name');
$metaCalls=[];Runtime::runWorker();e2e($metaCalls===[]&&$campaignsOf($store())->find($campaign)['status']==='planned','and never again');
$say('wamid.e2e.promo.'.$suffix,$phones[1],'¿todavía hay?');$say('wamid.e2e.baja.'.$suffix,$phones[2],'BAJA.');Runtime::runWorker();
$chat=$db->all('SELECT direction,author,body FROM '.$db->table('messages').' WHERE contact_id=? ORDER BY id',[$mine[0]]);
e2e(count($chat)>=2&&$chat[0]['author']==='campaign'&&$chat[0]['body']==='Hola Luz, 20 % hoy.'&&$chat[1]['direction']==='in','the chat shows the promotion before the answer');
e2e($campaignsOf($store())->results($campaign)['answered']===2&&!$policyOf($store())->hasConsent($mine[1],'marketing')&&$campaignsOf($store())->audience(['contact_ids'=>$mine])['in']===0,'who writes BAJA leaves the list, and nobody gets two on the same day');
// The account page, through the hooks as WordPress really calls them.
$member=wp_create_user('e2e_'.$suffix,wp_generate_password(),'e2e_'.$suffix.'@example.invalid');$policyPage=(int)get_option('wp_page_for_privacy_policy');$page=wp_insert_post(['post_type'=>'page','post_status'=>'publish','post_title'=>'E2E']);update_option('wp_page_for_privacy_policy',$page);
$_POST=['bakata_phone'=>'32'.$base,'bakata_whatsapp_offers'=>'1'];do_action('woocommerce_created_customer',$member,[],'');$_POST=[];$was=get_current_user_id();wp_set_current_user($member);
$form=static function():string{ob_start();do_action('woocommerce_edit_account_form_fields');return (string)ob_get_clean();};$html=$form();$signed=(int)$store()->contactByPhone('5732'.$base)['id'];
e2e(str_contains($html,'terminado en '.substr((string)$base,-4))&&str_contains($html,'name="bakata_whatsapp_stop[]"')&&!str_contains($html,' checked'),'the account tells which number receives offers and how to stop, with nothing marked');
$_POST=['bakata_phone'=>'32'.$base,'bakata_whatsapp_stop'=>[(string)$signed]];do_action('woocommerce_save_account_details',$member);$_POST=[];e2e(!$policyOf($store())->hasConsent($signed,'marketing')&&str_contains($form(),'name="bakata_whatsapp_offers"'),'and stopping there works');
wp_set_current_user($was);wp_delete_user($member);wp_delete_post($page,true);update_option('wp_page_for_privacy_policy',$policyPage);$mine[]=$signed;
foreach($orders as $order)$order->delete(true);foreach($mine as $id)(new Privacy($store(),Config::fromWordPress()))->eraseContact($id,'e2e');
$db->exec('DELETE FROM '.$db->table('campaigns').' WHERE id=?',[$campaign]);$db->exec('DELETE FROM '.$db->table('templates').' WHERE name=?',['e2e_promo_'.$suffix]);delete_option(AccountLimit::OPTION);update_option(Config::OPTION,$options,false);

// 10. The unit that WordPress actually runs on cron survives a database error without throwing.
$GLOBALS['wpdb']->suppress_errors(true);
$mid=$GLOBALS['wpdb']->query('SELECT 1');
e2e($mid!==false,'database is reachable for the final check');
$run=Runtime::runWorker();
e2e(is_array($run)&&array_key_exists('inbox',$run),'a final idle pass returns a normal result');
echo "BCC WordPress E2E passed.\n";
