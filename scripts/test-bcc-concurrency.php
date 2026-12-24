<?php
declare(strict_types=1);
// Deterministic interleavings for the queue worker: lease fencing, lazy claims, stale owners, cap reservation.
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
use Bakata\Core\WhatsApp\{BudgetGuard,CircuitBreaker,Config,Dispatcher,FixedClock,InboundProcessor,MetaApiException,Migrator,Operator,PdoDb,Policy,Sender,SendResult,Store,Worker};

function cc(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC concurrency: '.$label);}

/** Calls $hook($job) inside send(), then succeeds, throws what the script says, or both. */
final class HookSender implements Sender
{
    public array $sentJobs=[];
    /** @param list<?\Throwable> $script */
    public function __construct(private ?\Closure $hook=null,private array $script=[]) {}
    public function send(array $job,array $contact): SendResult
    {
        if($this->hook!==null)($this->hook)($job);
        $next=array_shift($this->script);
        if($next!==null)throw $next;
        $this->sentJobs[]=(int)$job['id'];
        return new SendResult('wamid.cc.'.$job['id'],null,null);
    }
}

function cc_env(array $settings=[],?Sender $sender=null): array
{
    $db=PdoDb::memory();$clock=new FixedClock(1700000000); // Tue 17:13 America/Bogota
    $config=new Config($settings+['monthly_budget_minor'=>1000000],static fn(string $n):?string=>$n==='HASH_KEY'?'cc-key':null);
    (new Migrator($db))->migrate();
    $store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);
    $sender??=new HookSender();
    $breaker=new CircuitBreaker($store,$config,$clock);
    $dispatcher=new Dispatcher($store,$policy,$config,$clock,$sender,$breaker,new BudgetGuard($store,$config));
    $inbound=new InboundProcessor($store,$config,$policy);
    return compact('db','clock','config','store','policy','sender','breaker','dispatcher','inbound');
}
function cc_jobs(array $e,int $n,string $prefix='j'): array
{
    $c=$e['store']->contact('CO.'.$prefix.mt_rand(),null);$ids=[];
    for($i=1;$i<=$n;$i++)$ids[]=(int)$e['store']->enqueue("$prefix:$i:".$c['id'],(int)$c['id'],'utility','template',['messaging_product'=>'whatsapp','type'=>'template'],'test')['id'];
    return $ids;
}
function cc_status(array $e,int $id): string { return (string)$e['store']->outbox($id)['status']; }

// 1. Lease: owner-fenced acquire/renew/release; a stale owner can never release its successor's lease.
$e=cc_env();$s=$e['store'];
$a=$s->acquireLease('lease:t',150);
cc($a!==null&&$s->acquireLease('lease:t',150)===null,'second acquire is refused while held');
$e['clock']->advance(151);
$b=$s->acquireLease('lease:t',150);
cc($b!==null&&$b!==$a,'an expired lease can be taken over with a new token');
$s->releaseLease('lease:t',$a);
cc($s->acquireLease('lease:t',150)===null,'stale release leaves the successor lease intact');
$s->releaseLease('lease:t',$b);
cc($s->acquireLease('lease:t',150)!==null,'owner release frees the lease');

// 2. A slow live pass (91 s and 121 s of work inside send) excludes a second worker and sends exactly once under cap=1.
foreach([91,121] as $slow){
    $e=cc_env(['daily_message_cap'=>1]);$ids=cc_jobs($e,1,"slow$slow");
    $skips=[];
    $sender=new HookSender(function(array $job) use (&$e,&$skips,$slow):void{
        $e['clock']->advance($slow);
        $second=(new Worker($e['store'],$e['inbound'],$e['dispatcher'],$e['clock']))->run();
        $skips[]=$second['skipped']??'ran';
    });
    $e['dispatcher']=new Dispatcher($e['store'],$e['policy'],$e['config'],$e['clock'],$sender,$e['breaker'],new BudgetGuard($e['store'],$e['config']));
    (new Worker($e['store'],$e['inbound'],$e['dispatcher'],$e['clock']))->run();
    cc($skips===['lease'],"second worker skipped by the lease after {$slow}s of work");
    cc(count($sender->sentJobs)===1&&cc_status($e,$ids[0])==='sent','row sent exactly once ('.$slow.'s)');
    cc($e['store']->counter(Dispatcher::SENT_DAY_KEY)===1,'cap counter is 1 ('.$slow.'s)');
}

// 3. Claims are taken one at a time, so a slow job never leaves later rows pre-claimed (and wrongly ambiguous);
//    the pass also stops starting work once its time budget is spent.
$e=cc_env();$ids=cc_jobs($e,3,'lazy');
$sender=new HookSender(function(array $job) use ($e):void{ $e['clock']->advance(130); });
$e['dispatcher']=new Dispatcher($e['store'],$e['policy'],$e['config'],$e['clock'],$sender,$e['breaker'],new BudgetGuard($e['store'],$e['config']));
$run=(new Worker($e['store'],$e['inbound'],$e['dispatcher'],$e['clock']))->run();
cc(cc_status($e,$ids[0])==='sent','first job sent');
cc(cc_status($e,$ids[1])==='queued'&&cc_status($e,$ids[2])==='queued','later rows were never claimed');
cc($e['store']->recover()['ambiguous']===0,'recovery finds nothing to mark ambiguous');
cc(($run['outbox']['stopped']??'')==='time_budget','pass reports the spent time budget');

// 4. Stale owner after an operator resend: the old claim cannot revalidate, send or settle; the new owner sends once.
$e=cc_env();$ids=cc_jobs($e,1,'stale');
$old=$e['store']->claim('outbox',1)[0];
$e['clock']->advance(Store::LOCK_SECONDS+1);
cc($e['store']->recover()['ambiguous']===1&&cc_status($e,$ids[0])==='ambiguous','expired claim becomes ambiguous');
cc(Operator::resolveAmbiguous($e['store'],$ids[0],'resend','wp:1')===true,'operator resends');
$run=$e['dispatcher']->run();
cc($run['sent']===1&&count($e['sender']->sentJobs)===1,'new owner sends once');
cc($e['store']->renewClaim($old)===false,'old claim cannot be revalidated');
cc($e['store']->settle($old,['status'=>'failed','error'=>'stale'])===false&&cc_status($e,$ids[0])==='sent','old claim cannot settle over the new outcome');

// 5. Cap slots are reserved before sending and released when nothing was sent.
$e=cc_env(['daily_message_cap'=>1],new HookSender(null,[new MetaApiException('Spam rate limit',400,131048,false),null]));$ids=cc_jobs($e,2,'cap');
$run=$e['dispatcher']->run();
cc($run['failed']===1&&$run['sent']===1&&cc_status($e,$ids[1])==='sent','failed send frees its slot for the next job under cap=1');
cc($e['store']->counter(Dispatcher::SENT_DAY_KEY)===1,'only the real send holds a slot');

// 6. Once the breaker opens, the rest of the batch is left untouched.
$e=cc_env(['breaker_threshold'=>1],new HookSender(null,[new MetaApiException('down',503,0,true),null]));$ids=cc_jobs($e,2,'brk');
$run=$e['dispatcher']->run();
cc(count($e['sender']->sentJobs)===0&&($run['stopped']??'')==='circuit_or_kill','batch stops when the breaker opens');
cc(cc_status($e,$ids[1])==='queued','remaining row stays queued');

// 7. A late non-success settlement never demotes a status that already advanced.
$e=cc_env();$ids=cc_jobs($e,1,'demote');
$job=$e['store']->claim('outbox',1)[0];
$e['store']->applyStatus(['wamid'=>'wamid.d','status'=>'delivered','opaque'=>'outbox:'.$job['id'].':'.substr((string)$job['lock_token'],0,12),'errors'=>[]]);
$e['store']->settle($job,['status'=>'ambiguous','error'=>'transport outcome unknown']);
cc(cc_status($e,$ids[0])==='delivered','delivered is not demoted to ambiguous');

// 8. A lone marketing intent is not blocked by its own row; the next one inside the window is.
$e=cc_env();$c=$e['store']->contact('CO.mkt',null);
$e['policy']->consent((int)$c['id'],'marketing',true,'fixture',['ref'=>'unit']);
$tpl=['messaging_product'=>'whatsapp','type'=>'template'];
$m1=$e['store']->enqueue('mkt:1',(int)$c['id'],'marketing','template',$tpl,'test');
$run=$e['dispatcher']->run();
cc($run['sent']===1&&cc_status($e,(int)$m1['id'])==='sent','first marketing intent is sent');
$m2=$e['store']->enqueue('mkt:2',(int)$c['id'],'marketing','template',$tpl,'test');
$run=$e['dispatcher']->run();
cc($run['blocked']===1&&$e['store']->outbox((int)$m2['id'])['error']==='frequency_cap','the frequency cap still applies to the next one');

echo "BCC concurrency checks passed.\n";
