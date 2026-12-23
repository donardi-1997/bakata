<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/**
 * Drives the persistent queues: the webhook only stores verified events, this worker turns them
 * into conversations/status updates and sends due outbox intents.
 *
 * - Overlapping passes are prevented by an owner-fenced lease that outlives any single job
 *   (LEASE_SECONDS > Store::LOCK_SECONDS) and is released only by the pass that took it.
 * - Jobs are claimed one at a time; each queue has its own share of BUDGET_SECONDS (the inbox stops at half, the
 *   outbox at the full budget and always processes at least one job), so neither can starve the other and
 *   a pass finishes well inside its lease without ever pre-claiming rows it cannot reach.
 * - The kill switch skips the whole pass.
 * - Without a Dispatcher the outbox is left untouched (the WordPress factory only provides one
 *   when every live-send gate is open), so queued intents are never consumed by a non-live sender.
 */
final class Worker
{
    public const LEASE_KEY='worker:lease';
    public const LEASE_SECONDS=150;
    public const BUDGET_SECONDS=60;

    public function __construct(
        private Store $store,
        private InboundProcessor $inbound,
        private ?Dispatcher $dispatcher,
        private Clock $clock,
    ) {}

    /** @return array<string,mixed> */
    public function run(int $limit=20): array
    {
        if($this->store->config->killSwitch())return ['skipped'=>'kill_switch'];
        $lease=$this->store->acquireLease(self::LEASE_KEY,self::LEASE_SECONDS);
        if($lease===null)return ['skipped'=>'lease'];
        try{
            $start=$this->clock->now();
            $inboxDeadline=$start+intdiv(self::BUDGET_SECONDS,2);
            $result=['recovered'=>$this->store->recover(),'inbox'=>0,'inbox_failed'=>0,'outbox'=>null];
            for($i=0;$i<$limit&&$this->clock->now()<$inboxDeadline;$i++){
                $jobs=$this->store->claim('inbox',1);
                if($jobs===[])break;
                $this->inbound->processOne($jobs[0])?$result['inbox']++:$result['inbox_failed']++;
            }
            if($this->dispatcher!==null)$result['outbox']=$this->dispatcher->run($limit,$start+self::BUDGET_SECONDS);
            return $result;
        }finally{
            $this->store->releaseLease(self::LEASE_KEY,$lease);
        }
    }
}
