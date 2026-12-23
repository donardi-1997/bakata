<?php
declare(strict_types=1);
// Exact interleavings found by the second independent verification of the queue worker.
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Outbox.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Automation.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Inbound.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Operator.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Worker.php';
use Bakata\Core\WhatsApp\{BudgetGuard,CircuitBreaker,CloudApi,CloudSender,Config,Db,Dispatcher,FakeTransport,FixedClock,HttpResponse,InboundProcessor,MetaApiException,Migrator,Operator,PdoDb,Policy,Privacy,Sender,SendResult,Store,Worker};

function rr(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC round-2 regressions: '.$label);}

/** Db decorator that lets a test run code after (or instead of) a given statement. */
final class HookDb implements Db
{
    /** @var null|\Closure(string,array):void */ public ?\Closure $before=null;
    /** @var null|\Closure(string,array,int):void */ public ?\Closure $after=null;
    /** @var null|\Closure(string,array,int):int */ public ?\Closure $rowcount=null;
    public function __construct(private Db $inner) {}
    public function table(string $name): string { return $this->inner->table($name); }
    public function driver(): string { return $this->inner->driver(); }
    public function exec(string $sql,array $params=[]): int
    {
        if($this->before!==null)($this->before)($sql,$params);
        $n=$this->inner->exec($sql,$params);
        if($this->after!==null)($this->after)($sql,$params,$n);
        return $this->rowcount!==null?($this->rowcount)($sql,$n):$n;
    }
    public function all(string $sql,array $params=[]): array { return $this->inner->all($sql,$params); }
    public function one(string $sql,array $params=[]): ?array { return $this->inner->one($sql,$params); }
    public function insert(string $table,array $row,bool $ignore=false): int { return $this->inner->insert($table,$row,$ignore); }
    public function update(string $table,array $set,array $where): int { return $this->inner->update($table,$set,$where); }
    public function transaction(callable $fn): mixed { return $this->inner->transaction($fn); }
}

final class RrSender implements Sender
{
    public array $sentJobs=[];
    public function __construct(private ?\Closure $hook=null) {}
    public function send(array $job,array $contact): SendResult
    {
        $result=$this->hook!==null?($this->hook)($job):null;
        $this->sentJobs[]=(int)$job['id'];
        return new SendResult('wamid.rr.'.$job['id'],null,null);
    }
}

function rr_env(array $settings=[],?Sender $sender=null): array
{
    $raw=PdoDb::memory();$db=new HookDb($raw);$clock=new FixedClock(1700000000); // Tue 17:13 America/Bogota
    $config=new Config($settings+['monthly_budget_minor'=>1000000,'phone_number_id'=>'123456789'],
        static fn(string $n):?string=>match($n){'HASH_KEY'=>'rr-key','ACCESS_TOKEN'=>'rr-token',default=>null});
    (new Migrator($raw))->migrate();
    $store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);
    $sender??=new RrSender();$breaker=new CircuitBreaker($store,$config,$clock);
    $dispatcher=new Dispatcher($store,$policy,$config,$clock,$sender,$breaker,new BudgetGuard($store,$config));
    return ['db'=>$db,'raw'=>$raw,'clock'=>$clock,'config'=>$config,'store'=>$store,'policy'=>$policy,'sender'=>$sender,'breaker'=>$breaker,'dispatcher'=>$dispatcher,'inbound'=>new InboundProcessor($store,$config,$policy)];
}
function rr_with_sender(array $e,Sender $sender): array
{
    $e['sender']=$sender;
    $e['dispatcher']=new Dispatcher($e['store'],$e['policy'],$e['config'],$e['clock'],$sender,$e['breaker'],new BudgetGuard($e['store'],$e['config']));
    return $e;
}
function rr_jobs(array $e,int $n,string $p): array
{
    $c=$e['store']->contact('CO.'.$p.mt_rand(),null);$ids=[];
    for($i=1;$i<=$n;$i++)$ids[]=(int)$e['store']->enqueue("$p:$i:".$c['id'],(int)$c['id'],'utility','template',['messaging_product'=>'whatsapp','type'=>'template'],'test')['id'];
    return $ids;
}
function rr_status(array $e,int $id): string { return (string)$e['store']->outbox($id)['status']; }

// 1. A rejection that spans the cap window never refunds into the next window (no negative counter, no extra send).
$e=rr_env(['daily_message_cap'=>1]);
$first=rr_jobs($e,1,'expiry');
$e=rr_with_sender($e,new class($e['clock']) implements Sender {
    public int $calls=0;
    public function __construct(private FixedClock $clock) {}
    public function send(array $job,array $contact): SendResult
    {
        $this->calls++;
        if($this->calls===1){$this->clock->advance(86401);throw new MetaApiException('Spam rate limit',400,131048,false);}
        return new SendResult('wamid.exp.'.$job['id'],null,null);
    }
});
$e['dispatcher']->run();
rr(rr_status($e,$first[0])==='failed','first send was definitely rejected');
$more=rr_jobs($e,2,'expiry2');
$run=$e['dispatcher']->run();
rr($run['sent']===1&&$run['deferred']===1,'cap=1 still allows exactly one send in the new window ('.json_encode($run).')');
rr($e['store']->counter(Dispatcher::SENT_DAY_KEY)===1,'counter is 1, never negative');

// 2. When bookkeeping fails after Meta accepted the message, the send keeps its cap slot and is not marked failed.
$e=rr_env(['daily_message_cap'=>1]);$armed=false;$ids=rr_jobs($e,2,'post');
$e=rr_with_sender($e,new RrSender(function(array $job) use (&$armed):void{$armed=true;}));
$e['db']->before=function(string $sql) use (&$armed):void{
    if($armed&&str_starts_with($sql,'UPDATE wp_bcc_outbox SET')&&str_contains($sql,'locked_until=?')&&str_contains($sql,'lock_token=?')){$armed=false;throw new RuntimeException('db write failed');}
};
$e['dispatcher']->run();
rr(count($e['sender']->sentJobs)===1,'only one message left the building');
rr(rr_status($e,$ids[0])!=='failed','an accepted send is not recorded as a definite failure');
rr(rr_status($e,$ids[1])==='queued','the second job stays queued under cap=1');
rr($e['store']->counter(Dispatcher::SENT_DAY_KEY)===1,'the accepted send keeps its slot');
$e['clock']->advance(Store::LOCK_SECONDS+1);
rr($e['store']->recover()['ambiguous']===1&&rr_status($e,$ids[0])==='ambiguous','the unsettled row is reconciled as ambiguous, never resent');

// 3. A settlement already in flight cannot touch a row a successor has claimed.
$e=rr_env();$ids=rr_jobs($e,1,'fence');
$old=$e['store']->claim('outbox',1)[0];$fired=false;$armed=true;
$e['db']->after=function(string $sql) use (&$e,&$fired,&$armed,$ids):void{
    if(!$armed||$fired||!str_starts_with($sql,'UPDATE wp_bcc_outbox SET')||!str_contains($sql,'locked_until=?'))return;
    $fired=true;
    $e['store']->recover();
    Operator::resolveAmbiguous($e['store'],$ids[0],'resend','wp:1');
    $e['store']->claim('outbox',1);
};
$e['store']->settle($old,['status'=>'ambiguous','error'=>'transport outcome unknown']);
$armed=false;
rr($fired===true,'successor claimed the row while the old settlement was in flight');
rr(rr_status($e,$ids[0])==='sending','old settlement did not overwrite the successor claim');

// 4. A delivery receipt of an earlier attempt is not attributed to the resend.
$e=rr_env();$e['config']=new Config(['live_send'=>true,'phone_number_id'=>'123456789','monthly_budget_minor'=>1000000],static fn(string $n):?string=>match($n){'HASH_KEY'=>'rr-key','ACCESS_TOKEN'=>'rr-token',default=>null});
$ids=rr_jobs($e,1,'attempt');
$http=new FakeTransport();$http->push(new HttpResponse(200,json_encode(['messages'=>[['id'=>'wamid.attempt1']]])));
$cloud=new CloudSender(new CloudApi($e['config'],$http),$e['config']);
$job1=$e['store']->claim('outbox',1)[0];
$c=$e['store']->contactById((int)$job1['contact_id'])+['phone'=>'573001112233'];
$cloud->send(array_merge($job1,['payload'=>Store::decode($job1['payload'])]),$c);
preg_match('/"biz_opaque_callback_data":"([^"]+)"/',(string)$http->requests[0]['body'],$m);$oldOpaque=$m[1]??'';
rr(str_starts_with($oldOpaque,'outbox:'.$ids[0].':'),'opaque id carries an attempt token ('.$oldOpaque.')');
$e['store']->settle($job1,['status'=>'ambiguous','error'=>'transport outcome unknown']);
Operator::resolveAmbiguous($e['store'],$ids[0],'resend','wp:1');
$job2=$e['store']->claim('outbox',1)[0];
$e['store']->applyStatus(['wamid'=>'wamid.attempt1','status'=>'delivered','opaque'=>$oldOpaque,'errors'=>[]]);
$row=$e['store']->outbox($ids[0]);
rr($row['status']==='sending'&&$row['wamid']===null,'old attempt receipt does not advance the resend');
$e['store']->settle($job2,['status'=>'sent','wamid'=>'wamid.attempt2','error'=>null]);
rr(rr_status($e,$ids[0])==='sent','resend settles on its own wamid without inheriting delivered');
$cloud2Opaque='outbox:'.$ids[0].':'.substr((string)$job2['lock_token'],0,12);
$applied=$e['store']->applyStatus(['wamid'=>'wamid.attempt2','status'=>'delivered','opaque'=>$cloud2Opaque,'errors'=>[]]);
rr(($applied['status']??'')==='delivered','the current attempt receipt still applies');

// 5. A sustained inbox backlog cannot starve a due outbox row.
$e=rr_env();$c=$e['store']->contact('CO.backlog',null);
for($i=1;$i<=20;$i++)$e['inbound']->accept(['kind'=>'message','key'=>"bl:$i",'wamid'=>"w.bl.$i",'bsuid'=>'CO.backlog','phone'=>null,'type'=>'text','text'=>"m$i",'timestamp'=>$e['clock']->now()]);
$e['store']->enqueue('backlog:out',(int)$c['id'],'utility','template',['messaging_product'=>'whatsapp','type'=>'template'],'test');
$e['db']->after=function(string $sql) use ($e):void{ if(str_starts_with($sql,'UPDATE wp_bcc_inbox SET status=?, locked_until=0, error=NULL'))$e['clock']->advance(3); };
$run=(new Worker($e['store'],$e['inbound'],$e['dispatcher'],$e['clock']))->run();
rr(count($e['sender']->sentJobs)===1,'the due outbox row is sent in the same pass despite a slow inbox backlog');
rr($run['inbox']<20&&$run['inbox']>0,'the inbox stops at its own budget ('.$run['inbox'].' of 20)');

// 6. An inbox job claimed before an erasure cannot recreate the erased contact.
$e=rr_env();$e['store']->contact('CO.erased',null,'Ana');
$e['inbound']->accept(['kind'=>'message','key'=>'er:1','wamid'=>'w.er.1','bsuid'=>'CO.erased','phone'=>null,'type'=>'text','text'=>'hola','timestamp'=>$e['clock']->now()]);
$job=$e['store']->claim('inbox',1)[0];
$contact=$e['store']->contact('CO.erased',null);
(new Privacy($e['store'],$e['config']))->eraseContact((int)$contact['id'],'test');
rr($e['inbound']->processOne($job)===true,'the vanished job is skipped without error');
rr((int)$e['raw']->one('SELECT COUNT(*) n FROM '.$e['raw']->table('contacts').' WHERE bsuid=?',['CO.erased'])['n']===0,'no contact is recreated after erasure');
rr((int)$e['raw']->one('SELECT COUNT(*) n FROM '.$e['raw']->table('messages'))['n']===0,'no message is stored after erasure');

// 7. "Llegó" keeps the attempt identity, so the real delivery receipt still lands on the confirmed row.
$e=rr_env();$ids=rr_jobs($e,1,'confirmed');
$j=$e['store']->claim('outbox',1)[0];
$opaque='outbox:'.$ids[0].':'.substr((string)$j['lock_token'],0,12);
$e['store']->settle($j,['status'=>'ambiguous','error'=>'transport outcome unknown']);
rr(Operator::resolveAmbiguous($e['store'],$ids[0],'confirmed_sent','wp:1')===true,'operator confirms the message arrived');
$e['store']->applyStatus(['wamid'=>'wamid.confirmed','status'=>'delivered','opaque'=>$opaque,'errors'=>[]]);
$row=$e['store']->outbox($ids[0]);
rr($row['status']==='delivered'&&$row['wamid']==='wamid.confirmed','Llegó preserves receipt correlation');

// 8. A receipt that read the old attempt cannot write after a resend has been claimed by a successor.
$e=rr_env();$ids=rr_jobs($e,1,'atomic');
$j1=$e['store']->claim('outbox',1)[0];
$oldOpaque='outbox:'.$ids[0].':'.substr((string)$j1['lock_token'],0,12);
$e['store']->settle($j1,['status'=>'ambiguous','error'=>'transport outcome unknown']);
$fired=false;
$e['db']->before=function(string $sql) use (&$e,&$fired,$ids):void{
    if($fired||!str_starts_with($sql,'UPDATE wp_bcc_outbox SET')||!str_contains($sql,'wamid'))return;
    $fired=true;
    Operator::resolveAmbiguous($e['store'],$ids[0],'resend','wp:1');
    $e['store']->claim('outbox',1);
};
$applied=$e['store']->applyStatus(['wamid'=>'wamid.old','status'=>'delivered','opaque'=>$oldOpaque,'errors'=>[]]);
$e['db']->before=null;
$row=$e['store']->outbox($ids[0]);
rr($fired===true,'the resend was claimed between the receipt read and its write');
rr($row['status']==='sending'&&$row['wamid']===null,'the stale receipt wrote nothing on the successor claim');
// A bare "outbox:<id>" opaque (no attempt token) is never attributed by row id.
$e=rr_env();$ids=rr_jobs($e,1,'bare');$e['store']->claim('outbox',1);
rr($e['store']->applyStatus(['wamid'=>'wamid.bare','status'=>'delivered','opaque'=>'outbox:'.$ids[0],'errors'=>[]])===null&&rr_status($e,$ids[0])==='sending','bare row-id opaque does not attribute a receipt');

// 9. A pass that runs far past its original lease keeps it (renewed before each job and right before the send).
$e=rr_env();$abandoned=rr_jobs($e,1,'lease');$skips=[];
$e=rr_with_sender($e,new RrSender(function(array $job) use (&$e,&$skips):void{
    $e['clock']->advance(13);
    $skips[]=(new Worker($e['store'],$e['inbound'],null,$e['clock']))->run()['skipped']??'ran';
}));
$e['store']->claim('outbox',1);$e['clock']->advance(Store::LOCK_SECONDS+1);   // an abandoned claim: recover() will need a write
$due=rr_jobs($e,1,'lease2');
$e['db']->before=function(string $sql) use ($e):void{
    if(str_starts_with($sql,'UPDATE wp_bcc_outbox SET status=?, error=?'))$e['clock']->advance(90);                                   // slow recovery write
    if(str_starts_with($sql,'UPDATE wp_bcc_outbox SET locked_until=? WHERE id=? AND lock_token=? AND status=?'))$e['clock']->advance(48); // slow pre-send DB work
};
(new Worker($e['store'],$e['inbound'],$e['dispatcher'],$e['clock']))->run();
rr(count($e['sender']->sentJobs)===1&&rr_status($e,$due[0])==='sent','the due job was sent after a slow recovery');
rr($skips===['lease'],'a second worker never gets in while the first pass is still working ('.json_encode($skips).')');

// 10. MySQL reports 0 "changed rows" for an UPDATE that rewrites identical values: that must not read as "another attempt".
$e=rr_env();$ids=rr_jobs($e,1,'rowcount');
$j=$e['store']->claim('outbox',1)[0];$tokenOpaque='outbox:'.$ids[0].':'.substr((string)$j['lock_token'],0,12);
$e['store']->settle($j,['status'=>'sent','wamid'=>'wamid.rc','error'=>null]);
$e['db']->rowcount=static fn(string $sql,int $n):int=>(str_starts_with($sql,'UPDATE wp_bcc_outbox SET updated_at=?')&&str_contains($sql,'lock_token=?'))?0:$n;
$applied=$e['store']->applyStatus(['wamid'=>'wamid.rc','status'=>'delivered','opaque'=>$tokenOpaque,'errors'=>[]]);
$e['db']->rowcount=null;
rr($applied!==null,'a zero changed-rows count for the current attempt is not treated as a foreign attempt');

// 11. Lease ownership is judged against the clock after the database round trips, not before them.
$e=rr_env();$lease=$e['store']->acquireLease('lease:clock',10);
$e['db']->after=function(string $sql) use ($e):void{ if(str_starts_with($sql,'UPDATE wp_bcc_counters SET expires_at=?'))$e['clock']->advance(11); };
rr($e['store']->renewLease('lease:clock',$lease,10)===false,'a lease that expired during its own renewal is reported as lost');
$e['db']->after=null;

// 12. A transient database error (e.g. MySQL deadlock 1213) inside a pass never escapes run(): it is reported,
//     the lease is released and the next pass carries on (an uncaught exception would abort WP-Cron).
$e=rr_env();$c=$e['store']->contact('CO.deadlock',null);
$e['inbound']->accept(['kind'=>'message','key'=>'dl:1','wamid'=>'w.dl.1','bsuid'=>'CO.deadlock','phone'=>null,'type'=>'text','text'=>'hola','timestamp'=>$e['clock']->now()]);
$e['store']->enqueue('dl:out',(int)$c['id'],'utility','template',['messaging_product'=>'whatsapp','type'=>'template'],'test');
$boom=2;
$e['db']->before=function(string $sql) use (&$boom):void{
    if($boom>0&&(str_starts_with($sql,'UPDATE wp_bcc_inbox SET status=?, lock_token=?')||str_starts_with($sql,'UPDATE wp_bcc_outbox SET status=?, lock_token=?'))){$boom--;throw new RuntimeException('SQLSTATE[40001]: Deadlock found when trying to get lock');}
};
$worker=new Worker($e['store'],$e['inbound'],$e['dispatcher'],$e['clock']);
try{$first=$worker->run();}catch(\Throwable $t){rr(false,'run() let a database error escape: '.$t->getMessage());}
rr(($first['errors']??[])!==[],'the transient error is reported in the pass result');
$held=$e['store']->acquireLease(Worker::LEASE_KEY,10);rr($held!==null,'the lease was released after the failing pass');$e['store']->releaseLease(Worker::LEASE_KEY,(int)$held);
$e['db']->before=null;$e['clock']->advance(5);
$second=$worker->run();
rr(($second['inbox']??0)===1&&count($e['sender']->sentJobs)===1,'the next pass processes the inbox event and sends the row');

echo "BCC round-2 regression checks passed.\n";
