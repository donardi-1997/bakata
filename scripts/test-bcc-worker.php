<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Outbox.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Automation.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Inbound.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Worker.php';
use Bakata\Core\WhatsApp\{BudgetGuard,CircuitBreaker,Config,Dispatcher,FixedClock,InboundProcessor,Migrator,PdoDb,Policy,SimulatedSender,Store,Worker};

function cw(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC worker: '.$label);}

function wk_env(array $settings=[],bool $kill=false): array
{
    $db=PdoDb::memory();$clock=new FixedClock(1700000000);
    $config=new Config($settings+['monthly_budget_minor'=>100000],static fn(string $n):?string=>$n==='HASH_KEY'?'worker-key':null,$kill);
    (new Migrator($db))->migrate();
    $store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);
    $inbound=new InboundProcessor($store,$config,$policy);
    $sender=new SimulatedSender();
    $dispatcher=new Dispatcher($store,$policy,$config,$clock,$sender,new CircuitBreaker($store,$config,$clock),new BudgetGuard($store,$config));
    return compact('db','clock','config','store','policy','inbound','sender','dispatcher');
}
function wk_status(array $e,string $sql,array $args=[]): array { return $e['db']->all($sql,$args); }

// 1. The webhook only stores events; one worker pass turns them into conversations and sends queued intents.
$e=wk_env();$worker=new Worker($e['store'],$e['inbound'],$e['dispatcher'],$e['clock']);
$e['store']->contact('CO.worker','573001112233','Ana');
cw($e['inbound']->accept(['kind'=>'message','key'=>'msg:1','wamid'=>'wamid.1','bsuid'=>'CO.worker','phone'=>null,'type'=>'text','text'=>'hola'])===true,'accepted');
$contact=$e['store']->contact('CO.worker',null);
$intent=$e['store']->enqueue('intent:1',(int)$contact['id'],'service','text',['messaging_product'=>'whatsapp','type'=>'text','text'=>['body'=>'hola']],'test');
$run=$worker->run();
cw(($run['inbox']??0)===1,'inbox event processed');
cw($e['db']->one('SELECT status FROM '.$e['db']->table('inbox').' WHERE event_key=?',['msg:1'])['status']==='done','inbox row done');
cw(count($e['store']->history(1,10))===1,'inbound message stored in conversation');
cw(($run['outbox']['sent']??0)===1&&count($e['sender']->sent)===1,'queued intent dispatched');
$sent=$e['store']->outbox((int)$intent['id']);
cw($sent['status']==='sent'&&$sent['wamid']!==null,'outbox row marked sent');

// 2. Delivery status events reach applyStatus; template_status updates the catalog row.
$e['inbound']->accept(['kind'=>'status','key'=>'st:1','wamid'=>$sent['wamid'],'status'=>'delivered','opaque'=>null,'errors'=>[],'pricing_category'=>null]);
$e['inbound']->accept(['kind'=>'status','key'=>'st:unknown','wamid'=>'wamid.unknown','status'=>'read','opaque'=>null,'errors'=>[]]);
$e['db']->insert('templates',['name'=>'order_update','language'=>'es_CO','category'=>'UTILITY','status'=>'PENDING','purpose'=>'utility','components'=>'[]','quality'=>'','meta_id'=>'1','reason'=>'','synced_at'=>1]);
$e['inbound']->accept(['kind'=>'template_status','key'=>'tpl:1','name'=>'order_update','language'=>'es_CO','status'=>'REJECTED','reason'=>'INVALID_FORMAT']);
$e['inbound']->accept(['kind'=>'template_status','key'=>'tpl:2','name'=>'never_synced','language'=>'es_CO','status'=>'APPROVED','reason'=>null]);
$run=$worker->run();
cw(($run['inbox']??0)===4&&($run['inbox_failed']??-1)===0,'status and template events consumed without failures');
cw($e['store']->outbox((int)$intent['id'])['status']==='delivered','status webhook advanced outbox to delivered');
$tpl=$e['db']->one('SELECT status,reason FROM '.$e['db']->table('templates').' WHERE name=?',['order_update']);
cw($tpl['status']==='REJECTED'&&$tpl['reason']==='INVALID_FORMAT','template status applied');
cw($e['db']->one('SELECT COUNT(*) n FROM '.$e['db']->table('templates').' WHERE name=?',['never_synced'])['n']==0,'unknown template is ignored, not invented');

// 3. A poison event backs off, dies after MAX_ATTEMPTS and never blocks healthy events.
$e=wk_env();$worker=new Worker($e['store'],$e['inbound'],$e['dispatcher'],$e['clock']);
$e['inbound']->accept(['kind'=>'message','key'=>'msg:poison','wamid'=>'wamid.p','bsuid'=>null,'phone'=>null,'type'=>'text','text'=>'sin identidad']);
$e['store']->contact('CO.ok','573009998877','Luis');
$e['inbound']->accept(['kind'=>'message','key'=>'msg:ok','wamid'=>'wamid.ok','bsuid'=>'CO.ok','phone'=>null,'type'=>'text','text'=>'hola']);
$run=$worker->run();
cw(($run['inbox']??0)===1&&($run['inbox_failed']??0)===1,'poison fails, healthy event still processed');
$poison=$e['db']->one('SELECT * FROM '.$e['db']->table('inbox').' WHERE event_key=?',['msg:poison']);
cw($poison['status']==='pending'&&(int)$poison['next_attempt_at']>$e['clock']->now()&&(int)$poison['attempts']===1,'poison is rescheduled with backoff');
cw(!str_contains((string)$poison['error'],'sin identidad'),'failure reason does not echo message text');
cw($worker->run()['inbox']===0,'poison is not retried before its backoff');
for($i=0;$i<Store::MAX_ATTEMPTS+1;$i++){$e['clock']->advance(86400);$worker->run();}
$poison=$e['db']->one('SELECT status,attempts FROM '.$e['db']->table('inbox').' WHERE event_key=?',['msg:poison']);
cw($poison['status']==='dead'&&(int)$poison['attempts']===Store::MAX_ATTEMPTS,'poison goes dead after MAX_ATTEMPTS');

// 4. Without a dispatcher (live sending not allowed) the outbox is left untouched.
$e=wk_env();$worker=new Worker($e['store'],$e['inbound'],null,$e['clock']);
$c=$e['store']->contact('CO.idle',null);
$e['store']->enqueue('intent:idle',(int)$c['id'],'service','text',['messaging_product'=>'whatsapp','type'=>'text','text'=>['body'=>'x']],'test');
$run=$worker->run();
cw(array_key_exists('outbox',$run)&&$run['outbox']===null,'no dispatcher: outbox skipped');
cw($e['db']->one('SELECT status FROM '.$e['db']->table('outbox').' WHERE intent_key=?',['intent:idle'])['status']==='queued','intent stays queued');

// 5. Crash recovery: an expired send lock becomes ambiguous and is never resent.
$e=wk_env();$worker=new Worker($e['store'],$e['inbound'],$e['dispatcher'],$e['clock']);
$c=$e['store']->contact('CO.crash',null);
$e['store']->enqueue('intent:crash',(int)$c['id'],'service','text',['messaging_product'=>'whatsapp','type'=>'text','text'=>['body'=>'x']],'test');
$e['store']->claim('outbox',5);
$e['clock']->advance(Store::LOCK_SECONDS+5);
$run=$worker->run();
cw(($run['recovered']['ambiguous']??0)===1,'worker recovers interrupted send as ambiguous');
cw(count($e['sender']->sent)===0,'interrupted send is never resent');

// 6. A held lease (another worker running) skips the pass; the kill switch stops everything.
$e=wk_env();$worker=new Worker($e['store'],$e['inbound'],$e['dispatcher'],$e['clock']);
$e['inbound']->accept(['kind'=>'status','key'=>'st:lease','wamid'=>'w','status'=>'read','opaque'=>null,'errors'=>[]]);
$e['store']->bump('worker:lease',90);
cw(($worker->run()['skipped']??'')==='lease','held lease skips the pass');
cw($e['db']->one('SELECT status FROM '.$e['db']->table('inbox').' WHERE event_key=?',['st:lease'])['status']==='pending','skipped pass touches nothing');
$e['store']->resetCounter('worker:lease');
cw(($worker->run()['inbox']??0)===1,'lease is released after a pass');
cw($e['store']->counter('worker:lease')===0,'lease cleared in finally');
$e=wk_env([],true);$worker=new Worker($e['store'],$e['inbound'],$e['dispatcher'],$e['clock']);
$e['inbound']->accept(['kind'=>'status','key'=>'st:kill','wamid'=>'w','status'=>'read','opaque'=>null,'errors'=>[]]);
cw(($worker->run()['skipped']??'')==='kill_switch','kill switch skips the pass');

// 7. A late "sent" settle never downgrades a status that already advanced.
$e=wk_env();
$c=$e['store']->contact('CO.race',null);
$i=$e['store']->enqueue('intent:race',(int)$c['id'],'service','text',['messaging_product'=>'whatsapp','type'=>'text','text'=>['body'=>'x']],'test');
$job=$e['store']->claim('outbox',1)[0];
$e['store']->applyStatus(['wamid'=>'wamid.race','status'=>'read','opaque'=>'outbox:'.$job['id'].':'.substr((string)$job['lock_token'],0,12),'errors'=>[]]);
cw($e['store']->settle($job,['status'=>'sent','wamid'=>'wamid.race','error'=>null])===true,'settle still succeeds');
$row=$e['store']->outbox((int)$job['id']);
cw($row['status']==='read'&&$row['wamid']==='wamid.race','settle(sent) does not overwrite read; wamid still recorded');
$e=wk_env();
$c=$e['store']->contact('CO.race2',null);
$e['store']->enqueue('intent:race2',(int)$c['id'],'service','text',['messaging_product'=>'whatsapp','type'=>'text','text'=>['body'=>'x']],'test');
$job=$e['store']->claim('outbox',1)[0];
$e['store']->settle($job,['status'=>'sent','wamid'=>'wamid.r2','error'=>null]);
cw($e['store']->outbox((int)$job['id'])['status']==='sent','normal settle(sent) still sets sent');

echo "BCC worker checks passed.\n";
