<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';

use Bakata\Core\WhatsApp\{Config,FixedClock,Migrator,PdoDb,Store};

function check_store(bool $ok,string $label): void { if (!$ok) { throw new RuntimeException('BCC store assertion failed: '.$label); } }
function throws_store(callable $fn,string $class,string $label): void {
    try { $fn(); } catch (Throwable $e) { check_store($e instanceof $class,$label.' wrong exception'); return; }
    check_store(false,$label.' did not throw');
}

$db=PdoDb::memory();
$clock=new FixedClock(1_700_000_000);
$config=new Config([],static fn(string $name): ?string => $name==='HASH_KEY'?'unit-test-key':null);
$migrator=new Migrator($db);
check_store($migrator->version()===0,'fresh schema version');
check_store($migrator->migrate()===\Bakata\Core\WhatsApp\Schema::VERSION,'migration applies');
check_store($migrator->migrate()===\Bakata\Core\WhatsApp\Schema::VERSION,'migration idempotent');
foreach (['contacts','conversations','messages','inbox','outbox','consents','suppression','templates','audit','order_events','attributions','carts','campaigns','counters','meta'] as $table) {
    check_store($db->one("SELECT name FROM sqlite_master WHERE type='table' AND name=?",['wp_bcc_'.$table])!==null,'table '.$table);
}
$store=new Store($db,$clock,$config);

// Contact identity is BSUID/hashed phone; phone is encrypted at rest and never returned by normal reads.
$c=$store->contact('CO.abc123','573001112233','Ana','ana_user');
check_store((int)$c['id']>0 && $c['bsuid']==='CO.abc123' && $c['phone_hash']===hash_hmac('sha256','phone:573001112233','unit-test-key'),'contact identity');
check_store($c['phone_enc']!==null && $c['phone_enc']!=='573001112233' && $store->phoneOf($c)==='573001112233','phone vault');
$same=$store->contact('CO.abc123',null,'Ana nueva');
check_store((int)$same['id']===(int)$c['id'] && $same['name']==='Ana nueva','BSUID idempotency');
$byPhone=$store->contact(null,'573001112233');
check_store((int)$byPhone['id']===(int)$c['id'],'phone hash links identity');
throws_store(fn()=>$store->contact(null,null),InvalidArgumentException::class,'contact needs identity');

// One open conversation per contact and message deduplication by WAMID.
$conversation=$store->conversation((int)$c['id']);
$conversation2=$store->conversation((int)$c['id']);
check_store((int)$conversation['id']===(int)$conversation2['id'],'open conversation unique');
$msg=$store->addMessage($conversation,'in','text','Hola','customer','wamid.1');
$duplicate=$store->addMessage($conversation,'in','text','Hola','customer','wamid.1');
check_store($msg>0 && $duplicate===0,'message WAMID deduplication');
check_store(count($store->history((int)$conversation['id']))===1,'message history');
check_store((int)$store->conversationById((int)$conversation['id'])['unread']===1,'unread count');

// Inbox receipt is atomic and worker claims are bounded/recoverable.
$event=['key'=>'msg:wamid.1','kind'=>'message','wamid'=>'wamid.1'];
check_store($store->receive($event)===true && $store->receive($event)===false,'inbox atomic dedup');
$jobs=$store->claim('inbox',10);
check_store(count($jobs)===1 && $jobs[0]['status']==='processing' && (int)$jobs[0]['attempts']===1,'inbox claim lock');
$recovery=$store->recover();
check_store($recovery['requeued']===0,'active lock not reclaimed');
$clock->advance(Store::LOCK_SECONDS+1);
$recovery=$store->recover();
check_store($recovery['requeued']===1,'expired inbox lock requeued');
$jobs=$store->claim('inbox',10);
check_store(count($jobs)===1 && (int)$jobs[0]['attempts']===2,'reclaimed inbox job');
$store->inboxDone($jobs[0]);
check_store($db->one('SELECT status FROM wp_bcc_inbox WHERE id=?',[$jobs[0]['id']])['status']==='done','inbox done');

// Outbox is idempotent by intent; interrupted sends become ambiguous, never blindly retried.
$out=$store->enqueue('outbox:42',(int)$c['id'],'utility','template',['name'=>'cod_confirm'],'order',99,(int)$conversation['id']);
$out2=$store->enqueue('outbox:42',(int)$c['id'],'utility','template',['name'=>'different'],'order',99,(int)$conversation['id']);
check_store($out['created']===true && $out2['created']===false && (int)$out['id']===(int)$out2['id'],'outbox intent dedup');
$outJobs=$store->claim('outbox',10);
check_store(count($outJobs)===1 && $outJobs[0]['status']==='sending','outbox claim');
$recovery=$store->recover();
check_store($recovery['ambiguous']===0,'active outbox lock not ambiguous');
$clock->advance(Store::LOCK_SECONDS+1);
$recovery=$store->recover();
check_store($recovery['ambiguous']===1,'expired send becomes ambiguous');
check_store($store->outbox((int)$out['id'])['status']==='ambiguous','ambiguous is terminal until operator resolution');

// Explicit order-event and attribution deduplication primitives.
check_store($store->orderEvent('order:99:confirmed',99,'confirmed',(int)$c['id'])===true,'order event first');
check_store($store->orderEvent('order:99:confirmed',99,'confirmed',(int)$c['id'])===false,'order event duplicate');
$store->audit('operator','order.confirm','order','99',['phone'=>'573001112233','email'=>'a@example.test','safe'=>'ok']);
$audit=$db->one('SELECT detail FROM wp_bcc_audit ORDER BY id DESC LIMIT 1');
check_store(!str_contains((string)$audit['detail'],'573001112233') && !str_contains((string)$audit['detail'],'a@example.test')
    && str_contains((string)$audit['detail'],'[redacted]'),'audit redacts PII');

// Window counter and exponential backoff.
check_store($store->bump('daily:1',86400)===1 && $store->bump('daily:1',86400,2)===3 && $store->counter('daily:1')===3,'atomic counter');
check_store(Store::backoff(1)===60 && Store::backoff(3)===240 && Store::backoff(99)===3600,'bounded backoff');
echo "BCC store persistence checks passed.\n";
