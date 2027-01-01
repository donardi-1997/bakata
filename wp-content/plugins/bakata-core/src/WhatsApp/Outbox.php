<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;
require_once __DIR__.'/Media.php';

interface Sender { public function send(array $job,array $contact): SendResult; }

final class SimulatedSender implements Sender
{
    public array $sent=[];
    public function send(array $job,array $contact): SendResult
    {
        if(($job['payload']['simulation']??true)!==true) throw new \LogicException('Simulation sender refuses live payload.');
        $id='simulated.'.hash('sha256',(string)$job['intent_key']); $this->sent[]=['id'=>$id,'job'=>(int)$job['id']];
        return new SendResult($id,$contact['bsuid']??null,null);
    }
}

/** The private file of a queued photo or video is no longer there. Nothing was asked of Meta. */
final class MediaMissingException extends \RuntimeException {}

/** The service window closed while the file uploaded. The message was not sent. */
final class ServiceWindowClosedException extends \RuntimeException {}

final class CloudSender implements Sender
{
    public function __construct(private CloudApi $api,private Config $config,private ?MediaLibrary $media=null) {}
    public function send(array $job,array $contact): SendResult
    {
        if(!$this->config->liveSendAllowed()) throw new \LogicException('Live sending is disabled.');
        $payload=$job['payload'];
        // Lets an early delivery webhook find this row (and this attempt) before its wamid is recorded.
        $payload['biz_opaque_callback_data']??='outbox:'.(int)$job['id'].(isset($job['lock_token'])&&$job['lock_token']!==''?':'.substr((string)$job['lock_token'],0,12):'');
        if(!isset($payload['to'],$payload['recipient']) && (($contact['phone']??null)!==null || ($contact['bsuid']??null)!==null)) {
            $payload=MessageBuilder::recipient($contact['phone']??null,$contact['bsuid']??null)+$payload;
        }
        $kind=(string)($job['kind']??'');
        if($kind==='image'||$kind==='video'){
            $payload=$this->uploaded($kind,$payload);
            // An upload takes time: ask again right before the message leaves.
            if(isset($job['window_open'])&&!$job['window_open']()) throw new ServiceWindowClosedException('Service window closed during upload.');
        }
        return $this->api->send($payload);
    }

    /** Uploads the private file the intent names and builds the message around the id Meta gives it. */
    private function uploaded(string $kind,array $payload): array
    {
        // A video is held twice while it uploads: give the worker the same room wp-admin has.
        if(function_exists('wp_raise_memory_limit'))\wp_raise_memory_limit('admin');
        // The file is handed straight over: a copy kept here would stay in memory for the whole upload and send.
        $id=$this->api->uploadMedia($this->media?->read((string)($payload['_file']??''))??throw new MediaMissingException('Private media file not found.'),
            (string)($payload['_mime']??''));
        $to=array_intersect_key($payload,['to'=>0,'recipient'=>0]);
        return MessageBuilder::$kind($to,$id,(string)$payload['biz_opaque_callback_data'],(string)($payload[$kind]['caption']??''));
    }
}

final class CircuitBreaker
{
    public function __construct(private Store $store,private Config $config,private Clock $clock) {}
    public function open(): bool { return $this->store->counter('breaker:open')>0; }
    public function success(): void { $this->store->resetCounter('breaker:failures'); $this->store->resetCounter('breaker:open'); }
    public function failure(): void {
        $n=$this->store->bump('breaker:failures',(int)$this->config->get('breaker_cooldown'));
        if($n >= (int)$this->config->get('breaker_threshold')) $this->store->bump('breaker:open',(int)$this->config->get('breaker_cooldown'));
    }
}

final class BudgetGuard
{
    public function __construct(private Store $store,private Config $config) {}
    public function allowed(string $purpose,int $estimatedMinor): bool
    {
        $budget=(int)$this->config->get('monthly_budget_minor');
        if($budget<=0) return true; // no amount chosen: spending is counted, never blocked
        return $this->store->counter('budget:month')+$estimatedMinor <= $budget;
    }
    /** How many more messages at this price fit in the monthly amount. */
    public function room(int $estimatedMinor): int
    {
        $budget=(int)$this->config->get('monthly_budget_minor');if($budget<=0) return PHP_INT_MAX;
        $left=$budget-$this->store->counter('budget:month');
        return $left<0?0:($estimatedMinor>0?intdiv($left,$estimatedMinor):PHP_INT_MAX);
    }
    public function reserve(int $minor): int { return $this->store->bump('budget:month',31*86400,$minor); }
}

/**
 * Bounded outbox worker. Timeouts remain ambiguous; only definite failures are retried.
 *
 * Jobs are claimed one at a time right before they are processed, and the claim is re-validated
 * (and its lock extended) immediately before the network call, so a slow batch, a recovery pass or an
 * operator resolution can never leave a stale owner sending a row someone else now owns.
 */
final class Dispatcher
{
    public const SENT_DAY_KEY='sent:day';
    public const SERVICE_WINDOW_SECONDS=86400;
    private const DEFER_ATTENTION_SECONDS=900;
    private const DEFER_CAP_SECONDS=3600;

    public function __construct(private Store $store,private Policy $policy,private Config $config,private Clock $clock,private Sender $sender,private CircuitBreaker $breaker,private BudgetGuard $budget) {}

    /** Puts a job back in the queue without spending one of its attempts (the claim already counted it). */
    private function defer(array $job,string $reason,int $seconds): void
    {
        $this->store->settle($job,['status'=>'queued','next_attempt_at'=>$this->clock->now()+$seconds,'attempts'=>max(0,(int)$job['attempts']-1),'error'=>$reason]);
    }

    /** Daily cap slots are reserved atomically before sending and given back (same window only) when nothing was sent. */
    private function releaseSlot(int $slot): void { if($slot>0)$this->store->releaseSlot(self::SENT_DAY_KEY,$slot); }

    /** @param ?\Closure():bool $keepLease extends the caller's lease; false means it was lost and no further send may start */
    public function run(int $limit=20,?int $deadline=null,?\Closure $keepLease=null): array
    {
        $result=['sent'=>0,'blocked'=>0,'retry'=>0,'ambiguous'=>0,'failed'=>0,'deferred'=>0,'lost'=>0];
        if($this->config->killSwitch() || $this->breaker->open()) return $result+['stopped'=>'circuit_or_kill'];
        for($i=0;$i<$limit;$i++) {
            // The first job of a pass always runs, so a spent budget can never starve this queue entirely.
            if($i>0&&$deadline!==null&&$this->clock->now()>=$deadline) { $result['stopped']='time_budget'; break; }
            if($i>0&&$this->breaker->open()) { $result['stopped']='circuit_or_kill'; break; }
            if($keepLease!==null&&!$keepLease()) { $result['stopped']='lease_lost'; break; }
            $claimed=$this->store->claim('outbox',1);
            if($claimed===[]) break;
            $job=$claimed[0];
            $contact=$this->store->contactById((int)$job['contact_id']);
            if($contact===null) { $this->store->settle($job,['status'=>'blocked','error'=>'contact_not_found']); $result['blocked']++; continue; }
            $payload=Store::decode($job['payload']); $contact['phone']=$this->store->phoneOf($contact);
            // Meta delivers free-form text, buttons, photos and videos only within 24h of the customer's last message.
            $windowOpen=fn():bool=>($last=(int)($this->store->contactById((int)$job['contact_id'])['last_inbound_at']??0))>0&&$this->clock->now()-$last<self::SERVICE_WINDOW_SECONDS; // read fresh: the customer may write during an upload
            $inService=$windowOpen();
            if(in_array((string)$job['kind'],['text','buttons','image','video'],true)&&!$inService) { $this->store->settle($job,['status'=>'blocked','error'=>'outside_service_window']); $result['blocked']++; continue; }
            [$allowed,$reason]=$this->policy->canSend($contact,(string)$job['purpose'],$inService,(int)$job['id']);
            if(!$allowed&&$reason==='outside_attention_window') { $this->defer($job,$reason,self::DEFER_ATTENTION_SECONDS); $result['deferred']++; continue; }
            if(!$allowed) { $this->store->settle($job,['status'=>'blocked','error'=>$reason]); $result['blocked']++; continue; }
            // Turning campaigns off also holds what they already had in the queue.
            if($job['source']==='campaign'&&!$this->config->campaignsAllowed()) { $this->defer($job,'campaigns_off',self::DEFER_ATTENTION_SECONDS); $result['deferred']++; continue; }
            $estimate=(int)$this->config->get('price_'.(string)$job['purpose'].'_minor');
            if(!$this->budget->allowed((string)$job['purpose'],$estimate)) {
                // A campaign waits for the amount to be raised; anything else has lost its moment.
                if($job['source']==='campaign') { $this->defer($job,'budget',self::DEFER_CAP_SECONDS); $result['deferred']++; }
                else { $this->store->settle($job,['status'=>'blocked','error'=>'budget']); $result['blocked']++; }
                continue;
            }
            // Last gate before the network: we must still own this exact claim.
            if(!$this->store->renewClaim($job)) { $result['lost']++; continue; }
            // The store has no daily cap of its own; a slot is reserved only when the operator configured one.
            $cap=(int)$this->config->get('daily_message_cap');
            $slot=$cap>0?$this->store->reserveSlot(self::SENT_DAY_KEY,86400,$cap):0;
            if($slot===null) { $this->defer($job,'daily_cap',self::DEFER_CAP_SECONDS); $result['deferred']++; continue; }
            // Stopped, past its last day or with another text in Meta, after this message was taken from the queue.
            $gate=$job['source']==='campaign'?Marketing::gate($this->store,(string)$job['intent_key']):'';
            if($gate==='closed') { $this->releaseSlot($slot); $this->store->settle($job,['status'=>'cancelled','error'=>'campaign_closed']); $result['blocked']++; continue; }
            if($gate==='held') { $this->releaseSlot($slot); $this->defer($job,'template_changed',self::DEFER_ATTENTION_SECONDS); $result['deferred']++; continue; }
            unset($payload['_read']); // the text for the chat, never for Meta
            // Hard boundary: never start a network call without owning the pass lease for the whole call.
            if($keepLease!==null&&!$keepLease()) { $this->releaseSlot($slot); $this->defer($job,'lease_lost',30); $result['deferred']++; $result['stopped']='lease_lost'; break; }
            try {
                $sent=$this->sender->send(array_merge($job,['payload'=>$payload,'window_open'=>$windowOpen]),$contact);
            } catch(TransportException $e) {
                // The slot stays reserved: the message may have reached Meta.
                $this->breaker->failure(); $this->store->settle($job,['status'=>'ambiguous','error'=>'transport outcome unknown','next_attempt_at'=>$this->clock->now()]); $result['ambiguous']++; continue;
            } catch(MetaApiException $e) {
                if(in_array($job['kind'],['image','video'],true)&&$e->unproven()) {
                    // Same as a lost answer: never resent on its own, and the slot stays reserved.
                    $this->breaker->failure(); $this->store->settle($job,['status'=>'ambiguous','error'=>'transport outcome unknown','next_attempt_at'=>$this->clock->now()]); $result['ambiguous']++; continue;
                }
                $this->releaseSlot($slot);
                if($e->retryable && (int)$job['attempts']<Store::MAX_ATTEMPTS) { $this->store->settle($job,['status'=>'retry','next_attempt_at'=>$this->clock->now()+Store::backoff((int)$job['attempts']),'error'=>'retryable_meta_error']); $result['retry']++; }
                else { $this->store->settle($job,['status'=>'failed','error_code'=>$e->metaCode,'error'=>$e->getMessage()]); $result['failed']++; }
                // Only infrastructure trouble (throttling, 5xx) trips the breaker; a bad message must not stop all sending.
                if($e->retryable) $this->breaker->failure();
                continue;
            } catch(ServiceWindowClosedException) { $this->releaseSlot($slot); $this->store->settle($job,['status'=>'blocked','error'=>'outside_service_window']); $result['blocked']++; continue;
            } catch(MediaMissingException) { $this->releaseSlot($slot); $this->store->settle($job,['status'=>'failed','error'=>'media_missing']); $result['failed']++; continue;
            } catch(\Throwable $e) { $this->releaseSlot($slot); $this->store->settle($job,['status'=>'failed','error'=>'sender_failure']); $result['failed']++; continue; }
            // Meta accepted the message: from here on nothing may refund its slot or record it as a failure.
            // If bookkeeping breaks, the row stays 'sending' and recovery marks it ambiguous (never resent).
            $result['sent']++;
            try {
                $this->budget->reserve($estimate); $this->breaker->success();
                // The time of the attempt that worked stays in the row: Meta counts its daily limit by it.
                $this->store->settle($job,['status'=>'sent','wamid'=>$sent->wamid,'error'=>null,'next_attempt_at'=>$this->clock->now()]);
            } catch(\Throwable $e) {
                try { $this->store->audit('system','outbox.post_send_error','outbox',(string)$job['id'],['class'=>get_class($e)]); } catch(\Throwable) {}
            }
        }
        return $result;
    }
}
