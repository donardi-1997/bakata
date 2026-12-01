<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

final class InboundProcessor
{
    public function __construct(private Store $store,private Config $config,private Policy $policy,private ?Agent $agent=null){}
    /** Verify/normalize is performed before this method. It only receives typed events. */
    public function accept(array $event): bool
    {
        if(!isset($event['key'],$event['kind']))return false;
        $redacted=$event;
        // Keep only bounded, operational fields in the durable receipt.
        if(isset($redacted['phone']))$redacted['phone']=null;
        if(isset($redacted['text']))$redacted['text']=mb_substr((string)$redacted['text'],0,4096);
        return $this->store->receive($redacted);
    }
    public function processOne(array $job): void
    {
        $event=Store::decode($job['payload']);
        if(($event['kind']??'')==='preference') { $contact=$this->store->contact($event['bsuid']??null,$event['phone']??null); if(($event['value']??'')==='stop')$this->policy->suppress((int)$contact['id'],'marketing','webhook_preference'); $this->store->inboxDone($job);return; }
        if(($event['kind']??'')!=='message'){$this->store->inboxDone($job);return;}
        $contact=$this->store->contact($event['bsuid']??null,$event['phone']??null,$event['name']??null,$event['username']??null);$conversation=$this->store->conversation((int)$contact['id']);
        $text=(string)($event['text']??''); if($text!=='')$this->policy->handleInbound((int)$contact['id'],$text);
        $this->store->addMessage($conversation,'in',(string)($event['type']??'unsupported'),$text===''?null:$text,'customer',$event['wamid']??null,$event['media']??null,null,'received');
        if($this->agent!==null && ($conversation['mode']??'ai')==='ai' && $text!=='' && !$this->policy->isSuppressed($contact,'all'))$this->agent->respond(['conversation_id'=>$conversation['id']],$text,[]);
        $this->store->inboxDone($job);
    }
}

final class Rest
{
    public function __construct(private Config $config,private Store $store,private InboundProcessor $processor){}
    public function register(): void
    {
        if(!function_exists('register_rest_route'))return;
        register_rest_route('bakata-bcc/v1','/webhook',['methods'=>['GET','POST'],'permission_callback'=>'__return_true','callback'=>[$this,'webhook']]);
    }
    public function webhook(object $request): object
    {
        $method=strtoupper((string)($request->get_method()??'GET'));
        if($method==='GET'){$challenge=WebhookSecurity::handshake((string)$request->get_param('hub_mode'),(string)$request->get_param('hub_verify_token'),(string)$request->get_param('hub_challenge'),$this->config->secret('VERIFY_TOKEN'));return $challenge===null?new \WP_Error('bcc_verify','Forbidden',['status'=>403]):new \WP_REST_Response($challenge,200);}
        $raw=(string)$request->get_body();$sig=$request->get_header('x-hub-signature-256');if(!WebhookSecurity::validSignature($raw,$sig,$this->config->secret('APP_SECRET')))return new \WP_Error('bcc_signature','Forbidden',['status'=>403]);
        try{$events=EventNormalizer::normalize($raw);$accepted=0;foreach($events as $e)$accepted+=(int)$this->processor->accept($e);return new \WP_REST_Response(['received'=>true,'accepted'=>$accepted],200);}catch(\Throwable $e){return new \WP_Error('bcc_payload','Invalid webhook',['status'=>400]);}
    }
}
