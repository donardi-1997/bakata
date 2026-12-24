<?php
declare(strict_types=1);
// Regression suite for data-handling defects found by independent verification.
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Outbox.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Automation.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Inbound.php';
use Bakata\Core\WhatsApp\{BudgetGuard,CircuitBreaker,CloudApi,CloudSender,Config,Dispatcher,FakeTransport,FixedClock,HttpResponse,InboundProcessor,Migrator,PdoDb,Policy,Privacy,SimulatedSender,Store};

function df(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC data fixes: '.$label);}
function df_env(array $settings=[]): array
{
    $db=PdoDb::memory();$clock=new FixedClock(1700000000);
    $config=new Config($settings+['monthly_budget_minor'=>1000000,'phone_number_id'=>'123456789'],
        static fn(string $n):?string=>match($n){'HASH_KEY'=>'df-key','ACCESS_TOKEN'=>'df-token',default=>null});
    (new Migrator($db))->migrate();
    $store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);
    return ['db'=>$db,'clock'=>$clock,'config'=>$config,'store'=>$store,'policy'=>$policy,'inbound'=>new InboundProcessor($store,$config,$policy)];
}
function df_drain(array $e): void { while(($jobs=$e['store']->claim('inbox',1))!==[])$e['inbound']->processOne($jobs[0]); }

// 1. Retention matches exact key prefixes: SQL "_" must not widen "csat_score:" to "csatXscore:".
$e=df_env();$s=$e['store'];$now=$e['clock']->now();$cutoff=$now-30*86400;
foreach(['csatXscore:99','csatXrequest:99','aiXcache:zz','csat_scoreX:1','xai:cache:1'] as $key)$s->meta($key,'unrelated');
$s->meta('csat_score:1',Store::json(['score'=>5,'at'=>$cutoff-5]));
$s->meta('csat_request:1',(string)($cutoff-5));
$s->meta('ai:cache:old',Store::json(['text'=>'t','usage'=>[],'expires_at'=>$now-1]));
(new Privacy($s,$e['config']))->purge($cutoff);
foreach(['csatXscore:99','csatXrequest:99','aiXcache:zz','csat_scoreX:1','xai:cache:1'] as $key)df($s->meta($key)==='unrelated','unrelated key kept: '.$key);
df($s->meta('csat_score:1')===null&&$s->meta('csat_request:1')===null&&$s->meta('ai:cache:old')===null,'real expired keys are still purged');

// 2. Phone-only delivery receipts are found and removed by an erasure.
$e=df_env();$phone='573004445566';
$e['store']->contact(null,$phone,'Eva');
$e['inbound']->accept(['kind'=>'status','key'=>'st:phone','wamid'=>'w.1','status'=>'delivered','opaque'=>null,'errors'=>[],'bsuid'=>null,'phone'=>$phone]);
$e['inbound']->accept(['kind'=>'status','key'=>'st:other','wamid'=>'w.2','status'=>'delivered','opaque'=>null,'errors'=>[],'bsuid'=>null,'phone'=>'573001110000']);
$row=$e['db']->one('SELECT payload FROM '.$e['db']->table('inbox').' WHERE event_key=?',['st:phone']);
df(!str_contains((string)$row['payload'],$phone)&&!str_contains((string)$row['payload'],'phone_enc'),'status receipt keeps neither the phone nor a sealed copy');
(new Privacy($e['store'],$e['config']))->eraseContact((int)$e['store']->contactByPhone($phone)['id'],'test');
$left=array_column($e['db']->all('SELECT event_key FROM '.$e['db']->table('inbox')),'event_key');
df(!in_array('st:phone',$left,true)&&in_array('st:other',$left,true),'erase removes that receipt only');

// 3. last_inbound_at is the customer's message time, never the processing time, and only moves forward.
$e=df_env();$now=$e['clock']->now();$e['store']->contact('CO.win',null);
$e['inbound']->accept(['kind'=>'message','key'=>'m:old','wamid'=>'w.old','bsuid'=>'CO.win','phone'=>null,'type'=>'text','text'=>'viejo','timestamp'=>$now-86401]);
df_drain($e);
$contact=$e['store']->contact('CO.win',null);
df((int)$contact['last_inbound_at']===$now-86401,'delayed event keeps its own timestamp');
$e['store']->enqueue('free:text',(int)$contact['id'],'service','text',['messaging_product'=>'whatsapp','type'=>'text','text'=>['body'=>'x']],'test');
$dispatcher=new Dispatcher($e['store'],$e['policy'],$e['config'],$e['clock'],new SimulatedSender(),new CircuitBreaker($e['store'],$e['config'],$e['clock']),new BudgetGuard($e['store'],$e['config']));
$run=$dispatcher->run();
df($run['sent']===0&&$run['blocked']===1,'a 24h+1s old message does not open the free-form window');
$e['inbound']->accept(['kind'=>'message','key'=>'m:new','wamid'=>'w.new','bsuid'=>'CO.win','phone'=>null,'type'=>'text','text'=>'nuevo','timestamp'=>$now-60]);
df_drain($e);
df((int)$e['store']->contact('CO.win',null)['last_inbound_at']===$now-60,'a newer message moves it forward');
$e['inbound']->accept(['kind'=>'message','key'=>'m:late','wamid'=>'w.late','bsuid'=>'CO.win','phone'=>null,'type'=>'text','text'=>'reordenado','timestamp'=>$now-5000]);
df_drain($e);
df((int)$e['store']->contact('CO.win',null)['last_inbound_at']===$now-60,'an older, reordered message never moves it back');
$e['inbound']->accept(['kind'=>'message','key'=>'m:future','wamid'=>'w.future','bsuid'=>'CO.win','phone'=>null,'type'=>'text','text'=>'futuro','timestamp'=>$now+999999]);
df_drain($e);
df((int)$e['store']->contact('CO.win',null)['last_inbound_at']<=$now,'a future timestamp is not trusted');
// No timestamp: the receipt time counts, not the (later) processing time.
$e=df_env();$now=$e['clock']->now();$e['store']->contact('CO.rcpt',null);
$e['inbound']->accept(['kind'=>'message','key'=>'m:rcpt','wamid'=>'w.rcpt','bsuid'=>'CO.rcpt','phone'=>null,'type'=>'text','text'=>'sin hora']);
$e['clock']->advance(5000);df_drain($e);
df((int)$e['store']->contact('CO.rcpt',null)['last_inbound_at']===$now,'missing timestamp falls back to receipt time');

// 4. Live sends carry an outbox correlation id so an early status webhook can be matched.
$e=df_env(['live_send'=>true]);$http=new FakeTransport();
$http->push(new HttpResponse(200,json_encode(['messages'=>[['id'=>'wamid.live']]])));
$http->push(new HttpResponse(200,json_encode(['messages'=>[['id'=>'wamid.live2']]])));
$sender=new CloudSender(new CloudApi($e['config'],$http),$e['config']);
$c=$e['store']->contact(null,'573002223344');
$sender->send(['id'=>41,'payload'=>['messaging_product'=>'whatsapp','type'=>'text','text'=>['body'=>'x']]],$e['store']->contactById((int)$c['id'])+['phone'=>'573002223344']);
df(str_contains((string)$http->requests[0]['body'],'"biz_opaque_callback_data":"outbox:41"'),'default opaque correlation id is outbox:<id>');
$sender->send(['id'=>42,'payload'=>['messaging_product'=>'whatsapp','type'=>'template','biz_opaque_callback_data'=>'campaign:7:contact:1']],$e['store']->contactById((int)$c['id'])+['phone'=>'573002223344']);
df(str_contains((string)$http->requests[1]['body'],'campaign:7:contact:1')&&!str_contains((string)$http->requests[1]['body'],'outbox:42'),'an existing opaque value is preserved');

// 5. A receipt that arrives before its outbox row knows the wamid is retried instead of lost.
$e=df_env();$c=$e['store']->contact('CO.early',null);
$o=$e['store']->enqueue('early:1',(int)$c['id'],'utility','template',['messaging_product'=>'whatsapp','type'=>'template'],'test');
$e['inbound']->accept(['kind'=>'status','key'=>'st:early','wamid'=>'wamid.early','status'=>'delivered','opaque'=>null,'errors'=>[]]);
df_drain($e);
$inbox=$e['db']->one('SELECT status,attempts FROM '.$e['db']->table('inbox').' WHERE event_key=?',['st:early']);
df($inbox['status']==='pending'&&(int)$inbox['attempts']===1,'unmatched receipt is kept for a retry');
$job=$e['store']->claim('outbox',1)[0];$e['store']->settle($job,['status'=>'sent','wamid'=>'wamid.early','error'=>null]);
$e['clock']->advance(3600);df_drain($e);
df($e['store']->outbox((int)$o['id'])['status']==='delivered'&&$e['db']->one('SELECT status FROM '.$e['db']->table('inbox').' WHERE event_key=?',['st:early'])['status']==='done','retry applies the receipt once the row is known');
// A receipt that never matches (another system's message) is dropped after a few tries, not left dead.
$e['inbound']->accept(['kind'=>'status','key'=>'st:foreign','wamid'=>'wamid.foreign','status'=>'read','opaque'=>null,'errors'=>[]]);
for($i=0;$i<6;$i++){$e['clock']->advance(86400);df_drain($e);}
df($e['db']->one('SELECT status FROM '.$e['db']->table('inbox').' WHERE event_key=?',['st:foreign'])['status']==='done','a never-matching receipt ends as done, not dead');

echo "BCC data fixes checks passed.\n";
