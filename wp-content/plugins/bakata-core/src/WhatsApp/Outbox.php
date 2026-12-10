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

/** Operator text replies use the existing outbox and never call Meta directly. */
final class ManualReply
{
    public function __construct(private Store $store,private Policy $policy,private Config $config) {}

    /** Recheck ownership, activation and the original provider timestamp, not ingestion time. */
    public function eligibility(int $conversationId,int $operatorId): string
    {
        if(!$this->config->liveSendAllowed())return 'live_send_disabled';
        $conversation=$this->store->conversationById($conversationId);
        if($operatorId<=0||$conversation===null||$conversation['status']!=='open'||$conversation['mode']!=='human'
            ||(int)$conversation['assigned_to']!==$operatorId)return 'operator_not_assigned';
        $contact=$this->store->contactById((int)$conversation['contact_id']);
        if($contact===null||(($contact['bsuid']??null)===null&&$this->store->phoneOf($contact)===null))return 'contact_unavailable';
        [$allowed,$reason]=$this->policy->canSend($contact,'service',false);
        if(!$allowed)return $reason;
        $db=$this->store->db;
        $message=$db->one('SELECT wamid FROM '.$db->table('messages').' WHERE conversation_id=? AND direction=? ORDER BY id DESC LIMIT 1',[$conversationId,'in']);
        $wamid=$message['wamid']??null;
        if(!is_string($wamid)||$wamid==='')return 'service_window_unknown';
        $receipt=$db->one('SELECT payload FROM '.$db->table('inbox').' WHERE event_key=? AND kind=? AND status=?',[mb_substr('msg:'.$wamid,0,191),'message','done']);
        $event=Store::decode($receipt['payload']??null);
        $at=$event['timestamp']??null;$now=$this->store->clock->now();
        if(($event['wamid']??null)!==$wamid||($event['phone_number_id']??null)!==$this->config->get('phone_number_id')
            ||!is_int($at)||$at<=0||$at>$now)return 'service_window_unknown';
        if($now-$at>=86400)return 'service_window_expired';
        if(!(new BudgetGuard($this->store,$this->config))->allowed('service',(int)$this->config->get('price_service_minor')))return 'budget';
        return 'allowed';
    }

    public function enqueue(int $conversationId,int $operatorId,string $requestId,string $body): array
    {
        $body=trim(strip_tags($body));
        if($body===''||mb_strlen($body)>2000||preg_match('/\A[a-f0-9-]{36}\z/D',$requestId)!==1)return ['ok'=>false,'reason'=>'invalid_message'];
        $reason=$this->eligibility($conversationId,$operatorId);
        if($reason!=='allowed')return ['ok'=>false,'reason'=>$reason];
        $conversation=$this->store->conversationById($conversationId);
        if($conversation===null)return ['ok'=>false,'reason'=>'operator_not_assigned'];
        $key='manual:'.hash('sha256',$conversationId.':'.$operatorId.':'.$requestId);
        $payload=['messaging_product'=>'whatsapp','recipient_type'=>'individual','type'=>'text','text'=>['preview_url'=>false,'body'=>$body]];
        return $this->store->db->transaction(function()use($conversation,$conversationId,$operatorId,$key,$payload,$body):array{
            $reason=$this->eligibility($conversationId,$operatorId);
            if($reason!=='allowed')return ['ok'=>false,'reason'=>$reason];
            $row=$this->store->enqueue($key,(int)$conversation['contact_id'],'service','text',$payload,'manual:'.$operatorId,null,$conversationId);
            if($row['created']){
                $this->store->addMessage($conversation,'out','text',$body,'wp:'.$operatorId,null,null,(int)$row['id'],'queued');
                $this->store->audit('wp:'.$operatorId,'manual.reply.queued','conversation',(string)$conversationId);
            }
            return ['ok'=>true,'reason'=>$row['created']?'queued':'duplicate'];
        });
    }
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
            if(($job['source']??null)==='agent'&&($job['purpose']??null)==='service'){
                $conversation=$this->store->conversationById((int)$job['conversation_id']);
                if($conversation===null||$conversation['status']!=='open'||$conversation['mode']!=='ai'
                    ||(int)$conversation['contact_id']!==(int)$job['contact_id']){
                    $this->store->settle($job,['status'=>'blocked','error'=>'conversation_taken_over']);
                    $result['blocked']++;continue;
                }
            }
            if(str_starts_with((string)$job['source'],'manual:')){
                $operator=(int)substr((string)$job['source'],7);
                $reason=(new ManualReply($this->store,$this->policy,$this->config))->eligibility((int)$job['conversation_id'],$operator);
                if($reason!=='allowed'){
                    $this->store->settle($job,['status'=>'blocked','error'=>$reason]);
                    $result['blocked']++;continue;
                }
            }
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
