<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Outbox.php';
require_once __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Media.php';
require_once __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Operator.php';
use Bakata\Core\WhatsApp\{BudgetGuard,CircuitBreaker,Config,Dispatcher,FixedClock,Migrator,PdoDb,Policy,SimulatedSender,Store,CloudApi,CloudSender,FakeTransport,HttpResponse,TransportException,MediaLibrary,Operator,HttpTransport};
function po(bool $ok,string $s):void{if(!$ok)throw new RuntimeException('BCC policy/outbox: '.$s);}
$db=PdoDb::memory();$clock=new FixedClock(strtotime('2026-12-01 15:00:00 UTC'));$cfg=new Config(['monthly_budget_minor'=>10000,'price_utility_minor'=>100,'price_marketing_minor'=>100],static fn($n)=>$n==='HASH_KEY'?'k':null);(new Migrator($db))->migrate();$st=new Store($db,$clock,$cfg);$policy=new Policy($st,$cfg,$clock);$c=$st->contact('CO.user1','573001112233','Ana');$con=$st->conversation((int)$c['id']);
po($policy->withinAttentionWindow(new DateTimeImmutable('2026-12-01 10:00:00',new DateTimeZone('America/Bogota'))),'weekday window');po(!$policy->withinAttentionWindow(new DateTimeImmutable('2026-12-01 20:00:00',new DateTimeZone('America/Bogota'))),'night blocked');po(!$policy->withinAttentionWindow(new DateTimeImmutable('2026-12-06 10:00:00',new DateTimeZone('America/Bogota'))),'sunday blocked');
po($policy->handleInbound((int)$c['id'],' STOP ')==='suppressed','stop keyword');po($policy->isSuppressed($c,'marketing'),'suppression persisted');po($policy->handleInbound((int)$c['id'],'resume')==='resumed','resume keyword');$c=$st->contactById((int)$c['id']);po(!$policy->isSuppressed($c,'marketing'),'resume removes suppression');$policy->consent((int)$c['id'],'marketing',true,'fixture',['ref'=>'unit']);po($policy->canSend($c,'marketing')[0]===true,'consent and window allow marketing');
$sender=new SimulatedSender();$dispatcher=new Dispatcher($st,$policy,$cfg,$clock,$sender,new CircuitBreaker($st,$cfg,$clock),new BudgetGuard($st,$cfg));$out=$st->enqueue('outbox:test',(int)$c['id'],'utility','template',['simulation'=>true,'text'=>'hola'],'unit',null,(int)$con['id']);$r=$dispatcher->run();po($r['sent']===1&&count($sender->sent)===1,'simulated send');po($st->outbox((int)$out['id'])['status']==='sent','outbox settled');
$bad=$st->enqueue('outbox:blocked',(int)$c['id'],'marketing','template',['simulation'=>true,'text'=>'promo'],'unit');$policy->suppress((int)$c['id'],'marketing','test');$r=$dispatcher->run();po($r['blocked']===1&&$st->outbox((int)$bad['id'])['status']==='blocked','suppressed outbox blocked');
po((new BudgetGuard($st,new Config(['monthly_budget_minor'=>0])))->allowed('utility',1)===true,'without a chosen amount nothing is blocked');

// WA-13: queued photos and videos. Upload, then send; the window is checked again; nothing is resent after doubt.
$base=sys_get_temp_dir().DIRECTORY_SEPARATOR.'bcc-dispatch-'.bin2hex(random_bytes(6));mkdir($base);$root=$base.'/bakata-private-media';
register_shutdown_function(static function()use($base,$root):void{foreach(glob($root.'/{,.}[!.]*',GLOB_BRACE)?:[] as $f)@unlink($f);@rmdir($root);@rmdir($base);});
/** A fresh store with one customer who just wrote, a live CloudSender over a fake transport and one queued item. */
$media=static function(string $kind,int $inboundAgo=60) use($root):array{
    $db=PdoDb::memory();$clock=new FixedClock(strtotime('2026-12-01 15:00:00 UTC'));
    $cfg=new Config(['live_send'=>true,'phone_number_id'=>'123456789'],static fn($n)=>match($n){'HASH_KEY'=>'k','ACCESS_TOKEN'=>'test-token',default=>null});
    (new Migrator($db))->migrate();$st=new Store($db,$clock,$cfg);$policy=new Policy($st,$cfg,$clock);$http=new FakeTransport();
    $library=new MediaLibrary($st,$root,static fn():float=>1e12);
    $c=$st->contact('CO.media','573001112233','Ana');$con=$st->conversation((int)$c['id']);$db->update('contacts',['last_inbound_at'=>$clock->now()-60],['id'=>(int)$c['id']]);
    $st->setMode((int)$con['id'],'human',null,'test');
    $bytes=$kind==='video'?"\0\0\0\x10ftypmp42\0\0\0\0\0\0\0\x2cmoov\0\0\0\x24trak\0\0\0\x1cmdia\0\0\0\x14hdlr\0\0\0\0\0\0\0\0vide\0\0\0\0mdatframes":"\xFF\xD8\xFF\xC0\x00\x0B\x08\x00\x01\x00\x01\x01\x01\x11\x00\xFF\xDA\x00\x08\x01\x01\x00\x00\x3F\x00synthetic\xFF\xD9";
    $row=Operator::sendMedia($st,(int)$con['id'],$bytes,'Mira','wp:7',null,$library);
    $db->update('contacts',['last_inbound_at'=>$clock->now()-$inboundAgo],['id'=>(int)$c['id']]);
    $dispatcher=new Dispatcher($st,$policy,$cfg,$clock,new CloudSender(new CloudApi($cfg,$http),$cfg,$library),new CircuitBreaker($st,$cfg,$clock),new BudgetGuard($st,$cfg));
    return compact('db','clock','st','http','library','dispatcher','bytes')+['id'=>(int)$row['id'],'file'=>Store::decode($row['payload'])['_file']];
};
$uploaded=new HttpResponse(200,'{"id":"55555"}');$accepted=new HttpResponse(200,'{"messages":[{"id":"wamid.M"}]}');
foreach(['image'=>'image/jpeg','video'=>'video/mp4'] as $kind=>$mime){
    $m=$media($kind);$m['http']->push($uploaded)->push($accepted);$r=$m['dispatcher']->run();$out=$m['st']->outbox($m['id']);
    po($r['sent']===1&&$out['status']==='sent'&&$out['wamid']==='wamid.M',"$kind sent");
    po(count($m['http']->requests)===2&&str_ends_with($m['http']->requests[0]['url'],'/123456789/media')&&str_contains((string)$m['http']->requests[0]['body'],"Content-Type: $mime\r\n\r\n".$m['bytes']),"$kind uploaded first with its bytes");
    $sent=json_decode((string)$m['http']->requests[1]['body'],true);
    po(str_ends_with($m['http']->requests[1]['url'],'/123456789/messages')&&$sent['to']==='573001112233'&&$sent['type']===$kind&&$sent[$kind]===['id'=>'55555','caption'=>'Mira']
        &&preg_match('/\Aoutbox:'.$m['id'].':[a-f0-9]{12}\z/',$sent['biz_opaque_callback_data'])===1&&!isset($sent['_file'],$sent['_mime']),"$kind message names the uploaded media only");

    $m=$media($kind,86400);$r=$m['dispatcher']->run();
    po($r['blocked']===1&&$m['st']->outbox($m['id'])['error']==='outside_service_window'&&$m['http']->requests===[],"$kind outside the window at dispatch");
}
foreach(['upload'=>[],'send'=>[$uploaded]] as $step=>$before){
    // A lost answer, a gateway error or an unexplained server error: Meta may have taken it.
    foreach(['timeout'=>new TransportException('timeout'),'502'=>new HttpResponse(502,'<html>'),'500'=>new HttpResponse(500,'{"error":{"code":131000,"message":"Something went wrong"}}'),
        '200 empty'=>new HttpResponse(200,'{}'),'200 without id'=>new HttpResponse(200,'{"messaging_product":"whatsapp"}')] as $lost=>$failure){
    $m=$media('image');foreach($before as $answer)$m['http']->push($answer);$m['http']->push($failure);
    $r=$m['dispatcher']->run();po($r['ambiguous']===1&&$m['st']->outbox($m['id'])['status']==='ambiguous',"$step $lost is ambiguous");
    $calls=count($m['http']->requests);$m['clock']->advance(3600);$m['dispatcher']->run();
    po($calls===count($before)+1&&count($m['http']->requests)===$calls,"no automatic resend after an ambiguous $step $lost");
    }
    $m=$media('image');foreach($before as $answer)$m['http']->push($answer);$m['http']->push(new HttpResponse(429,'{"error":{"code":130429,"message":"Rate limit hit"}}'));
    $r=$m['dispatcher']->run();po($r['retry']===1&&$m['st']->outbox($m['id'])['status']==='retry',"throttled $step is retried");
    $m['clock']->advance(3600);$m['st']->resetCounter('breaker:failures');$m['http']->push($uploaded)->push($accepted);
    po($m['dispatcher']->run()['sent']===1,"the retry after a throttled $step uploads and sends");
    $m=$media('image');foreach($before as $answer)$m['http']->push($answer);$m['http']->push(new HttpResponse(400,'{"error":{"code":131053,"message":"Media upload error"}}'));
    $r=$m['dispatcher']->run();$out=$m['st']->outbox($m['id']);
    po($r['failed']===1&&$out['status']==='failed'&&(int)$out['error_code']===131053&&count($m['http']->requests)===count($before)+1,"rejected $step is final");
}
// The window closes while the file uploads: nothing is sent to the customer.
foreach(['image','video'] as $kind){
    $m=$media($kind,86398);
    $slow=new class($m['clock']) implements HttpTransport{
        public array $calls=[];
        public function __construct(private FixedClock $clock){}
        public function request(string $method,string $url,array $headers,?string $body,int $timeout):HttpResponse{
            $this->calls[]=$call=basename($url);if($call==='media'){$this->clock->advance(3);return new HttpResponse(200,'{"id":"55555"}');}
            return new HttpResponse(200,'{"messages":[{"id":"wamid.late"}]}');
        }
    };
    $cfg=new Config(['live_send'=>true,'phone_number_id'=>'123456789'],static fn($n)=>match($n){'HASH_KEY'=>'k','ACCESS_TOKEN'=>'test-token',default=>null});
    $r=(new Dispatcher($m['st'],new Policy($m['st'],$cfg,$m['clock']),$cfg,$m['clock'],new CloudSender(new CloudApi($cfg,$slow),$cfg,$m['library']),new CircuitBreaker($m['st'],$cfg,$m['clock']),new BudgetGuard($m['st'],$cfg)))->run();
    $out=$m['st']->outbox($m['id']);
    po($slow->calls===['media']&&$r['blocked']===1&&$r['sent']===0&&$out['status']==='blocked'&&$out['error']==='outside_service_window',"$kind window expired during upload");
}
// A message that arrives during the upload reopens the window: the reply still goes out.
$m=$media('image',86398);
$renew=new class($m['clock'],$m['db']) implements HttpTransport{
    public array $calls=[];
    public function __construct(private FixedClock $clock,private object $db){}
    public function request(string $method,string $url,array $headers,?string $body,int $timeout):HttpResponse{
        $this->calls[]=$call=basename($url);
        if($call!=='media')return new HttpResponse(200,'{"messages":[{"id":"wamid.renewed"}]}');
        $this->clock->advance(3);$this->db->exec('UPDATE '.$this->db->table('contacts').' SET last_inbound_at='.$this->clock->now());
        return new HttpResponse(200,'{"id":"55555"}');
    }
};
$cfg=new Config(['live_send'=>true,'phone_number_id'=>'123456789'],static fn($n)=>match($n){'HASH_KEY'=>'k','ACCESS_TOKEN'=>'test-token',default=>null});
$r=(new Dispatcher($m['st'],new Policy($m['st'],$cfg,$m['clock']),$cfg,$m['clock'],new CloudSender(new CloudApi($cfg,$renew),$cfg,$m['library']),new CircuitBreaker($m['st'],$cfg,$m['clock']),new BudgetGuard($m['st'],$cfg)))->run();
po($renew->calls===['media','messages']&&$r['sent']===1&&$m['st']->outbox($m['id'])['status']==='sent','a new inbound during the upload keeps the window open');
$m=$media('image');unlink($root.'/'.$m['file']);$r=$m['dispatcher']->run();$out=$m['st']->outbox($m['id']);
po($r['failed']===1&&$out['status']==='failed'&&$out['error']==='media_missing'&&$m['http']->requests===[]&&$m['st']->counter('breaker:failures')===0,'a missing local file fails cleanly without a request');

// Text, buttons and template keep their rules and payloads through the same sender.
$m=$media('image');$m['db']->exec('DELETE FROM '.$m['db']->table('outbox'));$c=$m['st']->contact('CO.media',null);
$to=['messaging_product'=>'whatsapp','type'=>'text','text'=>['body'=>'hola']];
$m['st']->enqueue('t:1',(int)$c['id'],'service','text',$to,'human');$m['http']->push($accepted);
po($m['dispatcher']->run()['sent']===1&&count($m['http']->requests)===1&&json_decode((string)$m['http']->requests[0]['body'],true)['text']===['body'=>'hola'],'text goes straight to messages');
$odd=$m['st']->enqueue('t:0',(int)$c['id'],'service','text',$to,'human');$m['http']->push(new HttpResponse(200,'{}'));
po($m['dispatcher']->run()['failed']===1&&$m['st']->outbox((int)$odd['id'])['status']==='failed','a text answer without message id stays failed');
$m['db']->update('contacts',['last_inbound_at'=>$m['clock']->now()-86400],['id'=>(int)$c['id']]);
$m['st']->enqueue('t:2',(int)$c['id'],'service','text',$to,'human');$m['st']->enqueue('b:1',(int)$c['id'],'service','buttons',['messaging_product'=>'whatsapp','type'=>'interactive'],'agent');
$m['st']->enqueue('p:1',(int)$c['id'],'utility','template',['messaging_product'=>'whatsapp','type'=>'template'],'test');$m['http']->push($accepted);
$r=$m['dispatcher']->run();po($r['blocked']===2&&$r['sent']===1&&count($m['http']->requests)===3,'outside the window text and buttons stay blocked and a template leaves');

echo "BCC policy and outbox checks passed.\n";
