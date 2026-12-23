<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/**
 * Drives the persistent queues: the webhook only stores verified events, this worker turns them
 * into conversations/status updates and sends due outbox intents.
 *
 * - Overlapping passes are prevented by a short lease; row claims stay atomic regardless.
 * - The kill switch skips the whole pass.
 * - Without a Dispatcher the outbox is left untouched (the WordPress factory only provides one
 *   when every live-send gate is open), so queued intents are never consumed by a non-live sender.
 */
final class Worker
{
    public const LEASE_KEY='worker:lease';
    public const LEASE_SECONDS=90;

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
        if($this->store->bump(self::LEASE_KEY,self::LEASE_SECONDS)>1)return ['skipped'=>'lease'];
        try{
            $result=['recovered'=>$this->store->recover(),'inbox'=>0,'inbox_failed'=>0,'outbox'=>null];
            foreach($this->store->claim('inbox',$limit) as $job){
                $this->inbound->processOne($job)?$result['inbox']++:$result['inbox_failed']++;
            }
            if($this->dispatcher!==null)$result['outbox']=$this->dispatcher->run($limit);
            return $result;
        }finally{
            $this->store->resetCounter(self::LEASE_KEY);
        }
    }
}
