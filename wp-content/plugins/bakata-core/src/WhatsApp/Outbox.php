<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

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

final class CloudSender implements Sender
{
    public function __construct(private CloudApi $api,private Config $config) {}
    public function send(array $job,array $contact): SendResult
    {
        if(!$this->config->liveSendAllowed()) throw new \LogicException('Live sending is disabled.');
        $payload=$job['payload'];
        if(!isset($payload['to'],$payload['recipient']) && (($contact['phone']??null)!==null || ($contact['bsuid']??null)!==null)) {
            $payload=MessageBuilder::recipient($contact['phone']??null,$contact['bsuid']??null)+$payload;
        }
        return $this->api->send($payload);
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
        if($budget<=0) return false;
        return $this->store->counter('budget:month')+$estimatedMinor <= $budget;
    }
    public function reserve(int $minor): int { return $this->store->bump('budget:month',31*86400,$minor); }
}

/** Bounded outbox worker. Timeouts remain ambiguous; only definite failures are retried. */
final class Dispatcher
{
    public function __construct(private Store $store,private Policy $policy,private Config $config,private Clock $clock,private Sender $sender,private CircuitBreaker $breaker,private BudgetGuard $budget) {}
    public function run(int $limit=20): array
    {
        $result=['sent'=>0,'blocked'=>0,'retry'=>0,'ambiguous'=>0,'failed'=>0];
        if($this->config->killSwitch() || $this->breaker->open()) return ['sent'=>0,'blocked'=>0,'retry'=>0,'ambiguous'=>0,'failed'=>0,'stopped'=>'circuit_or_kill'];
        foreach($this->store->claim('outbox',$limit) as $job) {
            $contact=$this->store->contactById((int)$job['contact_id']);
            if($contact===null) { $this->store->settle($job,['status'=>'blocked','error'=>'contact_not_found']); $result['blocked']++; continue; }
            $payload=Store::decode($job['payload']); $contact['phone']=$this->store->phoneOf($contact);
            [$allowed,$reason]=$this->policy->canSend($contact,(string)$job['purpose'],false);
            if(!$allowed) { $this->store->settle($job,['status'=>'blocked','error'=>$reason]); $result['blocked']++; continue; }
            $estimate=(int)$this->config->get('price_'.(string)$job['purpose'].'_minor');
            if(!$this->budget->allowed((string)$job['purpose'],$estimate)) { $this->store->settle($job,['status'=>'blocked','error'=>'budget']); $result['blocked']++; continue; }
            try {
                $sent=$this->sender->send(array_merge($job,['payload'=>$payload]),$contact);
                $this->budget->reserve($estimate); $this->breaker->success();
                $this->store->settle($job,['status'=>'sent','wamid'=>$sent->wamid,'error'=>null]); $result['sent']++;
            } catch(TransportException $e) {
                $this->breaker->failure(); $this->store->settle($job,['status'=>'ambiguous','error'=>'transport outcome unknown']); $result['ambiguous']++;
            } catch(MetaApiException $e) {
                if($e->retryable && (int)$job['attempts']<Store::MAX_ATTEMPTS) { $this->store->settle($job,['status'=>'retry','next_attempt_at'=>$this->clock->now()+Store::backoff((int)$job['attempts']),'error'=>'retryable_meta_error']); $result['retry']++; }
                else { $this->store->settle($job,['status'=>'failed','error_code'=>$e->metaCode,'error'=>$e->getMessage()]); $result['failed']++; }
                $this->breaker->failure();
            } catch(\Throwable $e) { $this->store->settle($job,['status'=>'failed','error'=>'sender_failure']); $result['failed']++; $this->breaker->failure(); }
        }
        return $result;
    }
}
