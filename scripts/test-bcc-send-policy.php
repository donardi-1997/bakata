<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Outbox.php';
use Bakata\Core\WhatsApp\{BudgetGuard,CircuitBreaker,Config,Dispatcher,FixedClock,MetaApiException,Migrator,PdoDb,Policy,Sender,SendResult,SimulatedSender,Store,TransportException};

function sp(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC send policy: '.$label);}

/** Scripted sender: each call pops the next behaviour (an exception to throw, or null to succeed). */
final class ScriptedSender implements Sender
{
    public int $calls=0;
    /** @param list<?\Throwable> $script */
    public function __construct(private array $script) {}
    public function send(array $job,array $contact): SendResult
    {
        $this->calls++;$next=array_shift($this->script);
        if($next!==null)throw $next;
        return new SendResult('wamid.scripted.'.$this->calls,null,null);
    }
}

function sp_env(array $settings=[],?Sender $sender=null): array
{
    $db=PdoDb::memory();$clock=new FixedClock(1700000000); // Tue 17:13 America/Bogota
    $config=new Config($settings+['monthly_budget_minor'=>1000000],static fn(string $n):?string=>$n==='HASH_KEY'?'send-policy-key':null);
    (new Migrator($db))->migrate();
    $store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);
    $sender??=new SimulatedSender();
    $breaker=new CircuitBreaker($store,$config,$clock);
    $dispatcher=new Dispatcher($store,$policy,$config,$clock,$sender,$breaker,new BudgetGuard($store,$config));
    return compact('db','clock','config','store','policy','sender','breaker','dispatcher');
}
function sp_contact(array $e,string $bsuid,?int $lastInboundAgo): array
{
    $c=$e['store']->contact($bsuid,null);
    if($lastInboundAgo!==null)$e['db']->update('contacts',['last_inbound_at'=>$e['clock']->now()-$lastInboundAgo],['id'=>(int)$c['id']]);
    return $e['store']->contactById((int)$c['id']);
}
function sp_text(string $body='x'): array { return ['messaging_product'=>'whatsapp','type'=>'text','text'=>['body'=>$body]]; }
function sp_tpl(): array { return ['messaging_product'=>'whatsapp','type'=>'template','template'=>['name'=>'order_update','language'=>['code'=>'es_CO']]]; }
function sp_row(array $e,string $key): array { return $e['db']->one('SELECT * FROM '.$e['db']->table('outbox').' WHERE intent_key=?',[$key]); }

// 1. Error codes with Meta policy/billing meaning are never retried, even behind a 5xx.
foreach([131048,131042,131045] as $code)sp(MetaApiException::classify(500,$code)===false&&MetaApiException::classify(400,$code)===false,'code '.$code.' is final');
sp(MetaApiException::classify(503,0)===true&&MetaApiException::classify(400,130429)===true,'transient errors still retry');

// 2. Enqueue refuses payloads Meta would reject: marketing/authentication must be templates.
$e=sp_env();$c=sp_contact($e,'CO.enq',null);
foreach([['marketing','text'],['marketing','buttons'],['authentication','text']] as [$purpose,$kind]){
    try{$e['store']->enqueue("bad:$purpose:$kind",(int)$c['id'],$purpose,$kind,sp_text(),'test');sp(false,"$purpose/$kind should be rejected");}
    catch(InvalidArgumentException $x){sp(true,'rejected');}
}
sp($e['store']->enqueue('ok:mkt',(int)$c['id'],'marketing','template',sp_tpl(),'test')['created']===true,'marketing template accepted');
sp($e['store']->enqueue('ok:svc',(int)$c['id'],'service','text',sp_text(),'test')['created']===true,'service text accepted');
sp($e['store']->enqueue('ok:utl',(int)$c['id'],'utility','text',sp_text(),'test')['created']===true,'utility text accepted');

// 3. 24h customer-service window: free-form messages need a recent inbound message; templates do not.
$e=sp_env();
$stale=sp_contact($e,'CO.stale',2*86400);$fresh=sp_contact($e,'CO.fresh',3600);$never=sp_contact($e,'CO.never',null);
$e['store']->enqueue('svc:stale',(int)$stale['id'],'service','text',sp_text(),'test');
$e['store']->enqueue('svc:never',(int)$never['id'],'service','text',sp_text(),'test');
$e['store']->enqueue('svc:fresh',(int)$fresh['id'],'service','text',sp_text(),'test');
$e['store']->enqueue('tpl:stale',(int)$stale['id'],'utility','template',sp_tpl(),'test');
$run=$e['dispatcher']->run();
sp($run['sent']===2&&$run['blocked']===2,'fresh text and stale template sent, stale/never text blocked');
sp(sp_row($e,'svc:stale')['status']==='blocked'&&sp_row($e,'svc:stale')['error']==='outside_service_window','stale text blocked with reason');
sp(sp_row($e,'svc:never')['status']==='blocked','contact that never wrote cannot get free-form text');
sp(sp_row($e,'svc:fresh')['status']==='sent'&&sp_row($e,'tpl:stale')['status']==='sent','allowed messages sent');

// 4. Attention window: outside business hours a non-service message is deferred, not killed; service replies inside 24h go out.
$e=sp_env();
$e['clock']->advance(4*3600); // 21:13 Bogota: closed
$fresh=sp_contact($e,'CO.night',600);$other=sp_contact($e,'CO.night2',null);
$e['store']->enqueue('night:svc',(int)$fresh['id'],'service','text',sp_text(),'test');
$e['store']->enqueue('night:utl',(int)$other['id'],'utility','template',sp_tpl(),'test');
$run=$e['dispatcher']->run();
sp($run['sent']===1&&sp_row($e,'night:svc')['status']==='sent','service reply inside the 24h window is not held by business hours');
$deferred=sp_row($e,'night:utl');
sp($deferred['status']==='queued'&&(int)$deferred['next_attempt_at']>$e['clock']->now()&&(int)$deferred['attempts']===0,'closed hours defer without consuming an attempt');
sp(($run['deferred']??0)===1&&$run['blocked']===0,'deferral is reported, not counted as blocked');
$sentAt=null;
for($i=0;$i<120&&$sentAt===null;$i++){
    $e['clock']->advance(900);$e['dispatcher']->run();
    if(sp_row($e,'night:utl')['status']==='sent')$sentAt=$e['clock']->now();
}
sp($sentAt!==null,'deferred message is sent once the attention window reopens');
$hour=(int)gmdate('G',$sentAt-5*3600);
sp($hour>=7&&$hour<19,'it was sent inside business hours (hour '.$hour.')');

// 5. Daily message cap defers the overflow instead of dropping it.
$e=sp_env(['daily_message_cap'=>2]);
$c=sp_contact($e,'CO.cap',null);
foreach([1,2,3] as $n)$e['store']->enqueue("cap:$n",(int)$c['id'],'utility','template',sp_tpl(),'test');
$run=$e['dispatcher']->run();
sp($run['sent']===2&&($run['deferred']??0)===1&&$run['blocked']===0,'cap reached: 2 sent, 1 deferred');
sp(sp_row($e,'cap:3')['status']==='queued','overflow stays queued');
$e['clock']->advance(86400+60);
$run=$e['dispatcher']->run();
sp($run['sent']===1&&sp_row($e,'cap:3')['status']==='sent','overflow sent after the cap window');

// 6. The circuit breaker counts infrastructure failures only, never per-message policy errors.
$policyErr=static fn()=>new MetaApiException('Spam rate limit',400,131048,false);
$e=sp_env(['breaker_threshold'=>2],new ScriptedSender([$policyErr(),$policyErr(),$policyErr()]));
$c=sp_contact($e,'CO.brk',null);
foreach([1,2,3] as $n)$e['store']->enqueue("brk:$n",(int)$c['id'],'utility','template',sp_tpl(),'test');
$run=$e['dispatcher']->run();
sp($run['failed']===3,'three policy failures settle as failed');
sp($e['breaker']->open()===false,'policy errors do not open the breaker');
$e=sp_env(['breaker_threshold'=>2],new ScriptedSender([new LogicException('live disabled'),new LogicException('live disabled')]));
$c=sp_contact($e,'CO.brk2',null);
foreach([1,2] as $n)$e['store']->enqueue("brk2:$n",(int)$c['id'],'utility','template',sp_tpl(),'test');
$e['dispatcher']->run();
sp($e['breaker']->open()===false,'local sender errors do not open the breaker');
$e=sp_env(['breaker_threshold'=>2],new ScriptedSender([new MetaApiException('down',503,0,true),new MetaApiException('down',503,0,true)]));
$c=sp_contact($e,'CO.brk3',null);
foreach([1,2] as $n)$e['store']->enqueue("brk3:$n",(int)$c['id'],'utility','template',sp_tpl(),'test');
$e['dispatcher']->run();
sp($e['breaker']->open()===true,'5xx failures still open the breaker');
$e=sp_env(['breaker_threshold'=>2],new ScriptedSender([new TransportException('timeout'),new TransportException('timeout')]));
$c=sp_contact($e,'CO.brk4',null);
foreach([1,2] as $n)$e['store']->enqueue("brk4:$n",(int)$c['id'],'utility','template',sp_tpl(),'test');
$e['dispatcher']->run();
sp($e['breaker']->open()===true,'transport failures still open the breaker');

echo "BCC send policy checks passed.\n";
