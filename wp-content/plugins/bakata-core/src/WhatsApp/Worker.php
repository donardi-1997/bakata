<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/**
 * Drives the persistent queues: the webhook only stores verified events, this worker turns them
 * into conversations/status updates and sends due outbox intents.
 *
 * - Overlapping passes are prevented by an owner-fenced lease that outlives any single job
 *   (LEASE_SECONDS > Store::LOCK_SECONDS) and is released only by the pass that took it.
 * - Files customers sent are copied last and sequentially: with budget to spare, or one per pass once overdue.
 * - Jobs are claimed one at a time; each queue has its own share of BUDGET_SECONDS (the inbox stops at half, the
 *   automations at three quarters, the outbox at the full budget and always processes at least one job), so none can starve another and
 *   a pass finishes well inside its lease without ever pre-claiming rows it cannot reach.
 * - The kill switch skips the whole pass.
 * - Without a Dispatcher the outbox is left untouched (the WordPress factory only provides one
 *   when every live-send gate is open), so queued intents are never consumed by a non-live sender.
 * - run() never throws: a transient database error (deadlock, lock wait, lost connection) ends the pass early, is
 *   reported in `errors` and leaves unprocessed rows for the next pass. An exception escaping a WP-Cron callback
 *   would abort every other hook of that request.
 */
final class Worker
{
    public const LEASE_KEY='worker:lease';
    public const LEASE_SECONDS=150;
    public const BUDGET_SECONDS=60;
    /** The slowest file: a 20 s lookup and a 30 s download through the commerce proxy. */
    public const MEDIA_SECONDS=50;
    /** How long a due file waits for a pass with room before it is tried anyway. */
    public const MEDIA_PATIENCE=3600;

    public function __construct(
        private Store $store,
        private InboundProcessor $inbound,
        private ?Dispatcher $dispatcher,
        private Clock $clock,
        private ?WorkflowEngine $workflows=null,
        private ?Marketing $campaigns=null,
        private ?MediaLibrary $media=null,
        private ?MediaSource $mediaSource=null,
    ) {}

    /** @return array<string,mixed> */
    public function run(int $limit=20): array
    {
        try{
            if($this->store->config->killSwitch())return ['skipped'=>'kill_switch'];
            $lease=$this->store->acquireLease(self::LEASE_KEY,self::LEASE_SECONDS);
        }catch(\Throwable $e){
            return ['skipped'=>'error','errors'=>[get_class($e)]];
        }
        if($lease===null)return ['skipped'=>'lease'];
        $result=['recovered'=>null,'inbox'=>0,'inbox_failed'=>0,'media'=>null,'workflows'=>null,'outbox'=>null,'errors'=>[]];
        $mediaLease=null;
        // Only the queue pass owns the worker lease. It is let go before files, whose own lease is released below.
        $releaseWorker=function()use(&$lease,&$result):void{
            if($lease===null)return;
            try{$this->store->releaseLease(self::LEASE_KEY,$lease);}
            catch(\Throwable $e){$result['errors'][]='release:'.get_class($e);} // the lease simply expires on its own
            $lease=null;
        };
        try{
            $start=$this->clock->now();
            $inboxDeadline=$start+intdiv(self::BUDGET_SECONDS,2);
            // Hard guard: the lease is extended before each job and right before each send, and the pass stops the
            // moment it is no longer the owner, however slow the database or Meta turn out to be.
            $keepLease=fn():bool=>$this->store->renewLease(self::LEASE_KEY,$lease,self::LEASE_SECONDS);
            // What a customer's message starts keeps to the same turn as the rest of the pass.
            $this->workflows?->pace(fn():bool=>$this->clock->now()<$start+intdiv(self::BUDGET_SECONDS*3,4)&&$keepLease());
            $result['recovered']=$this->store->recover();
            for($i=0;$i<$limit&&$this->clock->now()<$inboxDeadline;$i++){
                if(!$keepLease()){$result['skipped_after']='lease_lost';return $result;}
                $jobs=$this->store->claim('inbox',1);
                if($jobs===[])break;
                $this->inbound->processOne($jobs[0])?$result['inbox']++:$result['inbox_failed']++;
            }
            // Before the outbox, so an answer queued by an automation leaves in this same pass. A fault here never stops the outbox.
            try{if($this->workflows!==null)$result['workflows']=$this->workflows->tick($limit,$start+intdiv(self::BUDGET_SECONDS*3,4),$keepLease);}
            catch(\Throwable $e){$result['errors'][]='workflows:'.get_class($e);}
            // First what is already waiting. A campaign only takes the places left free, round after round while there is time.
            if($this->dispatcher!==null)do{
                $pass=$this->dispatcher->run($limit,$start+self::BUDGET_SECONDS,$keepLease);$fed=0;
                foreach($pass as $key=>$value)$result['outbox'][$key]=is_int($value)?(int)($result['outbox'][$key]??0)+$value:$value;
                if(!isset($pass['stopped'])&&$this->clock->now()<$start+self::BUDGET_SECONDS)
                    try{$fed=$this->campaigns?->feed($limit)??0;}
                    catch(\Throwable $e){$result['errors'][]='campaigns:'.get_class($e);}
            }while($fed>0);
            // Received files last, after everything already waiting, one at a time and outside the inbox job, whose retry
            // would replay automations. The worker lease is released first, so a slow file never makes the next minute
            // skip text. Downloads are serialized by their own lease, renewed before each file. A file starts only
            // while the pass still has room for its slowest case. So that busy passes cannot starve it until Meta drops
            // it, a file overdue for MEDIA_PATIENCE gets one try in a pass that had no room. Without a source (no access
            // token) no attempt is spent.
            try{
                $this->workflows?->pace(null);
                $releaseWorker();
                $this->media?->expire();
                if($this->media!==null&&$this->mediaSource!==null){
                    $mediaLease=$this->store->acquireLease(MediaLibrary::LEASE_KEY,MediaLibrary::LEASE_SECONDS);
                    if($mediaLease!==null){
                        $keepMedia=fn():bool=>$this->store->renewLease(MediaLibrary::LEASE_KEY,$mediaLease,MediaLibrary::LEASE_SECONDS);
                        for($i=0;$i<$limit;$i++){
                            $room=$this->clock->now()<=$start+self::BUDGET_SECONDS-self::MEDIA_SECONDS;
                            if(!$room&&$i>0)break;
                            if(!$keepMedia()){$mediaLease=null;break;}
                            $outcome=$this->media->fetch($this->mediaSource,$room?0:self::MEDIA_PATIENCE);if($outcome===null)break;
                            $result['media'][$outcome]=($result['media'][$outcome]??0)+1;
                            if(!$room)break;
                        }
                    }
                }
            }catch(\Throwable $e){$result['errors'][]='media:'.get_class($e);}
        }catch(\Throwable $e){
            $result['errors'][]=get_class($e);
        }finally{
            $this->workflows?->pace(null);
            $releaseWorker();
            if($mediaLease!==null){
                try{$this->store->releaseLease(MediaLibrary::LEASE_KEY,$mediaLease);}
                catch(\Throwable $e){$result['errors'][]='release:'.get_class($e);} // the lease simply expires on its own
                $mediaLease=null;
            }
        }
        return $result;
    }
}
