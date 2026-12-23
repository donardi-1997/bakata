<?php
declare(strict_types=1);
// BCC-01/02 offline checks: configuration gates and the official Cloud API adapter. Synthetic data only.
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';

use Bakata\Core\WhatsApp\{CloudApi,Config,EventNormalizer,FakeTransport,FixedClock,HttpResponse,MessageBuilder,MetaApiException,Phone,TransportException,WebhookSecurity};

function check(bool $ok,string $label): void { if (!$ok) { throw new RuntimeException('BCC meta assertion failed: '.$label); } }
function throws(callable $fn,string $class,string $label): void {
    try { $fn(); } catch (Throwable $e) { check($e instanceof $class,$label.' ('.get_class($e).')'); return; }
    check(false,$label.' did not throw');
}

$secrets=['ACCESS_TOKEN'=>'test-token','APP_SECRET'=>'app-secret','VERIFY_TOKEN'=>'verify-me','HASH_KEY'=>'k'];
$lookup=static fn(string $n): ?string => $secrets[$n] ?? null;

// --- Config: safe defaults, sanitizing, double gates, kill switch.
$default=new Config();
check($default->liveSendAllowed()===false && $default->campaignsAllowed()===false && $default->orderWritesAllowed()===false
    && $default->externalAiAllowed()===false,'everything blocked by default');
foreach (Config::FLAGS as $f) { check(Config::DEFAULTS[$f]===false,"flag $f off by default"); }
$s=Config::sanitize(['graph_version'=>'v99','phone_number_id'=>'abc','ai_provider'=>'evil','ai_endpoint'=>'http://x',
    'retention_days'=>1,'daily_message_cap'=>-5,'live_send'=>'yes','policy_payment'=>'<b>COD</b>','unknown'=>1]);
check($s['graph_version']==='v24.0' && $s['phone_number_id']==='' && $s['ai_provider']==='rules' && $s['ai_endpoint']===''
    && $s['retention_days']===30 && $s['daily_message_cap']===1 && $s['live_send']===false && $s['policy_payment']==='COD'
    && !isset($s['unknown']),'sanitize rejects invalid values');
$live=new Config(['live_send'=>true,'phone_number_id'=>'123456789','campaigns'=>true],$lookup);
check($live->liveSendAllowed() && $live->campaignsAllowed(),'live gates open only with flag, id and token');
check(!(new Config(['live_send'=>true,'phone_number_id'=>'123456789'],static fn()=>null))->liveSendAllowed(),'no token, no send');
check(!(new Config(['live_send'=>true,'phone_number_id'=>'123456789','campaigns'=>true],$lookup,true))->campaignsAllowed(),'kill switch wins');
check($live->secret('DB_PASSWORD')===null,'only whitelisted secrets');
check($live->secretStatus()===['ACCESS_TOKEN'=>true,'APP_SECRET'=>true,'VERIFY_TOKEN'=>true,'AI_API_KEY'=>false,'HASH_KEY'=>true,
    'AWS_ACCESS_KEY_ID'=>false,'AWS_SECRET_ACCESS_KEY'=>false,'AWS_SESSION_TOKEN'=>false],'secret status is boolean only');
check(!str_contains(json_encode($live->all()),'test-token'),'settings never contain secrets');
check($live->phoneHash('573001112233')===hash_hmac('sha256','phone:573001112233','k') && strlen($live->phoneHash('1'))===64,'keyed phone hash');
check(Phone::normalize('300 111 2233')==='573001112233' && Phone::normalize('+57 300-111-2233')==='573001112233'
    && Phone::normalize('0123')===null && Phone::last4('573001112233')==='2233','phone normalization');
check(Phone::isBsuid('CO.13491208655302741918') && Phone::isBsuid('US.ENT.abc123') && !Phone::isBsuid('573001112233'),'BSUID format');
$clock=new FixedClock(100); $clock->advance(50); check($clock->now()===150,'fixed clock');

// --- Webhook security: handshake and X-Hub-Signature-256.
check(WebhookSecurity::handshake('subscribe','verify-me','1158201444','verify-me')==='1158201444','handshake ok');
check(WebhookSecurity::handshake('subscribe','wrong','1','verify-me')===null,'bad verify token');
check(WebhookSecurity::handshake('subscribe','verify-me','<script>','verify-me')===null,'challenge charset');
check(WebhookSecurity::handshake('subscribe','','1','')===null,'unset verify token rejects');
$body='{"object":"whatsapp_business_account"}';
$sig='sha256='.hash_hmac('sha256',$body,'app-secret');
check(WebhookSecurity::validSignature($body,$sig,'app-secret'),'valid signature');
check(WebhookSecurity::validSignature($body,strtoupper(substr($sig,0,7)).substr($sig,7),'app-secret')===false,'prefix case');
check(!WebhookSecurity::validSignature($body.' ',$sig,'app-secret'),'tampered body');
check(!WebhookSecurity::validSignature($body,$sig,null) && !WebhookSecurity::validSignature($body,null,'app-secret')
    && !WebhookSecurity::validSignature($body,'sha256=zz','app-secret'),'missing or malformed signature');

// --- Event normalization: BSUID-only users, phones, statuses, template status, preferences.
$hook=json_encode(['object'=>'whatsapp_business_account','entry'=>[['id'=>'1','time'=>1764547200,'changes'=>[
    ['field'=>'messages','value'=>['messaging_product'=>'whatsapp','metadata'=>['phone_number_id'=>'106540352242922'],
        'contacts'=>[['profile'=>['name'=>"Cliente\x07 Prueba",'username'=>'cliente'],'user_id'=>'CO.111','wa_id'=>'573001112233'],
                     ['profile'=>['name'=>'Solo BSUID'],'user_id'=>'CO.222']],
        'messages'=>[
            ['from'=>'573001112233','from_user_id'=>'CO.111','id'=>'wamid.A','timestamp'=>'1764547200','type'=>'text','text'=>['body'=>'Hola, ¿tienen stock?']],
            ['from_user_id'=>'CO.222','id'=>'wamid.B','timestamp'=>'1764547201','type'=>'interactive','interactive'=>['type'=>'button_reply','button_reply'=>['id'=>'cod:confirm:9','title'=>'Confirmar']]],
            ['from_user_id'=>'CO.222','id'=>'wamid.C','timestamp'=>'1764547202','type'=>'audio','audio'=>['id'=>'99887766','mime_type'=>'audio/ogg','voice'=>true]],
            ['id'=>'wamid.D','type'=>'text','text'=>['body'=>'sin remitente']],
            ['from_user_id'=>'CO.222','id'=>'wamid.E','type'=>'weird_new_type'],
        ],
        'statuses'=>[
            ['id'=>'wamid.OUT','status'=>'failed','timestamp'=>'1764547300','recipient_user_id'=>'CO.222','biz_opaque_callback_data'=>'intent:42',
             'errors'=>[['code'=>131047,'title'=>'Re-engagement message']],'pricing'=>['category'=>'utility','type'=>'regular']],
            ['id'=>'wamid.OUT','status'=>'bogus'],
        ]]],
    ['field'=>'message_template_status_update','value'=>['event'=>'approved','message_template_id'=>7,'message_template_name'=>'cod_confirm','message_template_language'=>'es_CO']],
    ['field'=>'user_preferences','value'=>['user_preferences'=>[['user_id'=>'CO.111','wa_id'=>'573001112233','category'=>'marketing_messages','value'=>'stop','timestamp'=>1764547400],
        ['user_id'=>'CO.333','value'=>'maybe']]]],
]]]]);
$events=EventNormalizer::normalize($hook);
$by=[]; foreach ($events as $e) { $by[$e['key']]=$e; }
check(count($events)===7,'7 events (no-sender and invalid status dropped): '.count($events));
check($by['msg:wamid.A']['bsuid']==='CO.111' && $by['msg:wamid.A']['phone']==='573001112233' && $by['msg:wamid.A']['text']==='Hola, ¿tienen stock?'
    && $by['msg:wamid.A']['name']==='Cliente Prueba','text message with control chars stripped');
check($by['msg:wamid.B']['phone']===null && $by['msg:wamid.B']['bsuid']==='CO.222' && $by['msg:wamid.B']['reply_id']==='cod:confirm:9','BSUID-only button reply');
check($by['msg:wamid.C']['media']['id']==='99887766' && $by['msg:wamid.C']['media']['voice']===true,'voice note media');
check($by['msg:wamid.E']['type']==='unsupported','unknown type mapped to unsupported');
check($by['st:wamid.OUT:failed']['opaque']==='intent:42' && $by['st:wamid.OUT:failed']['errors'][0]['code']===131047
    && $by['st:wamid.OUT:failed']['pricing_category']==='utility','failed status with error, pricing and opaque id');
$tpl=array_values(array_filter($events,static fn($e)=>$e['kind']==='template_status'))[0];
check($tpl['name']==='cod_confirm' && $tpl['status']==='APPROVED','template status update');
$pref=array_values(array_filter($events,static fn($e)=>$e['kind']==='preference'));
check(count($pref)===1 && $pref[0]['value']==='stop' && $pref[0]['bsuid']==='CO.111','marketing stop preference');
check(EventNormalizer::normalize($hook)===$events,'deterministic keys for deduplication');
throws(fn()=>EventNormalizer::normalize('{"object":"page","entry":[]}'),InvalidArgumentException::class,'foreign object');
throws(fn()=>EventNormalizer::normalize(str_repeat(' ',EventNormalizer::MAX_BYTES+1)),InvalidArgumentException::class,'3 MB limit');
throws(fn()=>EventNormalizer::normalize('not json'),InvalidArgumentException::class,'invalid json');

// --- Message builder.
check(MessageBuilder::recipient('573001112233','CO.1')===['to'=>'573001112233'],'phone preferred');
check(MessageBuilder::recipient(null,'CO.1')===['recipient'=>'CO.1'],'BSUID recipient');
throws(fn()=>MessageBuilder::recipient('abc','nope'),InvalidArgumentException::class,'no recipient');
$t=MessageBuilder::template(['to'=>'573001112233'],'cod_confirm','es_CO',["Pedido\n #9",'$45.900'],'intent:1',['cod:confirm:9','cod:cancel:9']);
check($t['template']['components'][0]['parameters'][0]['text']==='Pedido #9' && $t['template']['components'][2]['index']==='1'
    && $t['biz_opaque_callback_data']==='intent:1','template payload');
throws(fn()=>MessageBuilder::template(['to'=>'1'],'Bad Name','es_CO',[],'x'),InvalidArgumentException::class,'template name');
throws(fn()=>MessageBuilder::text(['to'=>'1'],'','x'),InvalidArgumentException::class,'empty text');
throws(fn()=>MessageBuilder::text(['to'=>'1'],'hola','bad opaque!'),InvalidArgumentException::class,'opaque charset');
throws(fn()=>MessageBuilder::buttons(['to'=>'1'],'b',['a'=>'1','b'=>'2','c'=>'3','d'=>'4'],'x'),InvalidArgumentException::class,'max 3 buttons');
check(MessageBuilder::text(['to'=>'1'],'hola','x')['text']['preview_url']===false,'link previews disabled');

// --- Cloud API client through the fake transport.
$http=new FakeTransport();
$api=new CloudApi($live,$http);
$http->push(new HttpResponse(200,'{"messaging_product":"whatsapp","contacts":[{"input":"573001112233","wa_id":"573001112233","user_id":"CO.111"}],"messages":[{"id":"wamid.SENT"}]}'));
$r=$api->send(MessageBuilder::text(['to'=>'573001112233'],'hola','intent:7'));
check($r->wamid==='wamid.SENT' && $r->userId==='CO.111','send result');
check($http->requests[0]['url']==='https://graph.facebook.com/v24.0/123456789/messages' && $http->requests[0]['headers']['Authorization']==='Bearer test-token'
    && json_decode($http->requests[0]['body'],true)['biz_opaque_callback_data']==='intent:7','request shape');
$http->push(new HttpResponse(429,'{"error":{"code":130429,"message":"Rate limit hit"}}'));
try { $api->send(MessageBuilder::text(['to'=>'1'],'hola','x')); check(false,'429 should throw'); }
catch (MetaApiException $e) { check($e->retryable && $e->metaCode===130429,'throttling retryable'); }
$http->push(new HttpResponse(400,'{"error":{"code":131047,"message":"Re-engagement"}}'));
try { $api->send(MessageBuilder::text(['to'=>'1'],'hola','x')); check(false,'131047 should throw'); }
catch (MetaApiException $e) { check(!$e->retryable,'outside window not retryable'); }
$http->push(new HttpResponse(400,'{"error":{"code":131062,"message":"BSUID not supported"}}'));
try { $api->send(MessageBuilder::text(['recipient'=>'CO.1'],'hola','x')); check(false,'131062'); }
catch (MetaApiException $e) { check(!$e->retryable && $e->metaCode===131062,'BSUID unsupported is final'); }
$http->push(new TransportException('timeout'));
throws(fn()=>$api->send(MessageBuilder::text(['to'=>'1'],'hola','x')),TransportException::class,'timeout surfaces as ambiguous');
throws(fn()=>(new CloudApi($default,new FakeTransport()))->send(MessageBuilder::text(['to'=>'1'],'hola','x')),InvalidArgumentException::class,'no phone id');
check(MetaApiException::classify(503,0) && !MetaApiException::classify(400,0),'http fallback classification');
$http->push(new HttpResponse(200,'{"url":"https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=1","mime_type":"audio/ogg","sha256":"'.hash('sha256','OGG').'","file_size":3}'));
$media=$api->media('99887766');
$http->push(new HttpResponse(200,'OGG'));
check($api->download($media)==='OGG','media download integrity ok');
throws(fn()=>$api->download(['url'=>'https://evil.example/x','sha256'=>'','file_size'=>1,'mime_type'=>'']),InvalidArgumentException::class,'media host allowlist');
foreach(['http://lookaside.fbsbx.com/x','ftp://lookaside.fbsbx.com/x','//lookaside.fbsbx.com/x','https://lookaside.fbsbx.com@evil.example/x','https://evil.example/?h=lookaside.fbsbx.com'] as $badUrl){
    $before=count($http->requests);
    throws(fn()=>$api->download(['url'=>$badUrl,'sha256'=>'','file_size'=>1,'mime_type'=>'']),InvalidArgumentException::class,'media url refused: '.$badUrl);
    check(count($http->requests)===$before,'refused media url sends no request (token never leaves): '.$badUrl);
}
$http->push(new HttpResponse(200,'TAMPERED'));
throws(fn()=>$api->download($media),MetaApiException::class,'media sha mismatch');
throws(fn()=>$api->media('../me'),InvalidArgumentException::class,'media id format');
check(!str_contains(json_encode(array_map(static fn($q)=>$q['body'],$http->requests)),'test-token'),'token never in bodies');
echo "BCC config and Meta adapter checks passed.\n";
