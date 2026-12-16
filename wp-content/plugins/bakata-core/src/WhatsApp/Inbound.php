<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

final class InboundProcessor
{
    public function __construct(private Store $store,private Config $config,private Policy $policy,private ?Agent $agent=null,private ?MediaIngestor $media=null,private ?Satisfaction $satisfaction=null){}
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
        $text=(string)($event['text']??''); $preference=$text!==''?$this->policy->handleInbound((int)$contact['id'],$text):null;
        $this->store->addMessage($conversation,'in',(string)($event['type']??'unsupported'),$text===''?null:$text,'customer',$event['wamid']??null,$event['media']??null,null,'received');
        // A pending CSAT survey consumes the whole-message rating; no AI reply is needed.
        if($this->satisfaction!==null&&$this->satisfaction->record((int)$conversation['id'],$text)!==null){
            $this->store->inboxDone($job);
            return;
        }
        $replyInput=$text;
        if($replyInput===''&&$this->media!==null&&is_array($event['media']??null)){
            try{$replyInput=(string)($this->media->ingest($event)??'');}
            catch(\Throwable $e){
                $this->store->audit('system','media.error','conversation',(string)$conversation['id'],
                    ['reason'=>$e instanceof \InvalidArgumentException?'media_rejected':'media_error']);
            }
        }
        $this->maybeReply($conversation,$contact,$event,$job,$replyInput,$preference);
        $this->store->inboxDone($job);
    }

    /** Conservative text-only routing: unknown financial cases stay with an operator. */
    private static function financialHandoff(string $text): ?string
    {
        $fold=mb_strtolower(strip_tags($text),'UTF-8');
        if(preg_match('/\b(?:reembols\p{L}*|reinteg\p{L}*|devoluci[oó]n|devoluciones|retract\p{L}*|devolver|devolv\p{L}*|contracargo\p{L}*)\b/u',$fold)===1)return 'refund_review';
        if(preg_match('/\b(?:cancel\p{L}*|anul\p{L}*)\b/u',$fold)===1
            &&preg_match('/\b(?:pedido\p{L}*|orden(?:es)?|compra\p{L}*|pago\p{L}*)\b/u',$fold)===1)return 'cancellation_review';
        return null;
    }

    /**
     * Persists the agent answer as a suggested draft. An outbox intent is
     * created only when auto_reply is explicitly enabled; sending still
     * requires every Dispatcher gate. Preference keywords get no AI reply.
     */
    private function maybeReply(array $conversation,array $contact,array $event,array $job,string $text,?string $preference): void
    {
        if(($conversation['mode']??'ai')!=='ai'||$text===''||$preference!==null
            ||$this->policy->isSuppressed($contact,'all'))return;
        // Financial actions belong to an operator; do not let a FAQ or external
        // model promise a cancellation/refund or call a commercial tool.
        $reason=self::financialHandoff($text);
        if($reason!==null){
            $id=(int)$conversation['id'];
            $this->store->setMode($id,'human',null,'system');
            $this->store->audit('system','handoff.billing','conversation',(string)$id,['reason'=>$reason,'priority'=>'high']);
            return;
        }
        if($this->agent===null)return;
        try{
            // Contact stays in-process for identity checks; it is never persisted by the agent.
            $reply=$this->agent->respond(['conversation_id'=>(int)$conversation['id'],'contact'=>$contact],$text,[]);
            $body=mb_substr(trim((string)($reply['text']??'')),0,2000);
            if($body==='')return;
            // Synthetic receipt: reprocessing the same inbound event cannot duplicate the draft.
            $receipt=hash('sha256','reply:'.(string)($event['wamid']??$job['event_key']));
            $this->store->db->transaction(function()use($conversation,$contact,$body,$receipt):void{
                $current=$this->store->lockConversation((int)$conversation['id']);
                if($current===null||$current['status']!=='open'||$current['mode']!=='ai')return;
                $messageId=$this->store->addMessage($current,'out','text',$body,'agent','suggested.'.$receipt,null,null,'suggested');
                if($messageId>0&&$this->config->get('auto_reply')===true){
                    $row=$this->store->enqueue('reply:'.$receipt,(int)$contact['id'],'service','text',
                        ['messaging_product'=>'whatsapp','recipient_type'=>'individual','type'=>'text',
                            'text'=>['preview_url'=>false,'body'=>$body]],'agent',null,(int)$conversation['id']);
                    $this->store->db->update('messages',['outbox_id'=>(int)$row['id'],'status'=>(string)$row['status']],['id'=>$messageId]);
                }
            });
        }catch(\Throwable $e){
            $this->store->audit('system','agent.error','conversation',(string)$conversation['id'],
                ['reason'=>$e instanceof \LogicException?'provider_disabled_or_unconfigured':'provider_error']);
        }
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
