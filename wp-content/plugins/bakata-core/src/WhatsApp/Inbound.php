<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

final class InboundProcessor
{
    private const STATUS_MATCH_ATTEMPTS=3;
    /** Event time when it is plausible, else the moment the webhook stored the event; never the processing time. */
    private function receivedAt(array $event,array $job): int
    {
        $received=(int)($job['created_at']??0);
        $ts=(int)($event['timestamp']??0);
        return $ts>0&&$ts<=$received+300?$ts:$received;
    }
    public function __construct(private Store $store,private Config $config,private Policy $policy,private ?Agent $agent=null,private ?MediaIngestor $media=null,private ?Satisfaction $satisfaction=null,private ?WorkflowEngine $workflows=null,private ?Marketing $campaigns=null){}
    /** Verify/normalize is performed before this method. It only receives typed events. */
    public function accept(array $event): bool
    {
        if(!isset($event['key'],$event['kind']))return false;
        // App messages of another number of the account do not belong in these chats.
        $ours=(string)$this->config->get('phone_number_id');
        if(str_starts_with((string)$event['kind'],'echo')&&$ours!==''&&($event['phone_number_id']??'')!==$ours)return false;
        $redacted=$event;
        // Keep only bounded, operational fields in the durable receipt.
        if(isset($redacted['phone'])){
            $phone=(string)$redacted['phone'];$redacted['phone']=null;
            // A keyed hash lets an erasure find every row about the person. Events that must resolve a contact also keep
            // the number itself, sealed (never plaintext), even when a BSUID is present: real Meta messages carry both,
            // and the phone is what links them to a contact first known by phone (otherwise the same person is split in two).
            if(preg_match('/\A\d{8,15}\z/',$phone)===1){
                $redacted['phone_hash']=$this->config->phoneHash($phone);
                if(in_array($event['kind'],['message','preference','echo'],true))$redacted['phone_enc']=$this->store->sealPhone($phone);
            }
        }
        if(isset($redacted['text']))$redacted['text']=mb_substr((string)$redacted['text'],0,4096);
        return $this->store->receive($redacted);
    }
    /**
     * Processes one claimed inbox job. A failure never escapes: the job is rescheduled with backoff
     * (dead after MAX_ATTEMPTS) and only the exception class is stored, never message content.
     */
    public function processOne(array $job): bool
    {
        try{return $this->handle($job);}
        catch(\Throwable $e){$this->store->inboxFail($job,get_class($e));return false;}
    }
    /** @return bool false only when the job failed; a receipt kept for a retry still counts as handled */
    private function handle(array $job): bool
    {
        // An erasure deletes the claimed row: never create contacts or messages for a job that no longer exists.
        if(!$this->store->inboxHolds($job))return true;
        $event=Store::decode($job['payload']);
        if(($event['kind']??'')==='status') {
            // A receipt can beat the send settlement that records its wamid: retry a few times before giving up.
            $sent=$this->store->applyStatus($event);
            if($sent===null&&(int)$job['attempts']<self::STATUS_MATCH_ATTEMPTS) { $this->store->inboxFail($job,'status_unmatched');return true; }
            // The person stopped the offers of this shop inside WhatsApp: Meta asks not to write them again.
            if($sent!==null&&$sent['status']==='failed'&&(int)$sent['error_code']===131050&&($person=$this->store->contactById((int)$sent['contact_id']))!==null&&!$this->policy->isSuppressed($person,'marketing'))$this->policy->suppress((int)$sent['contact_id'],'marketing','meta_131050');
            $this->store->inboxDone($job);return true;
        }
        if(($event['kind']??'')==='template_status') { $this->store->applyTemplateStatus($event); $this->store->inboxDone($job);return true; }
        $phone=$this->store->openSealedPhone(isset($event['phone_enc'])?(string)$event['phone_enc']:null);
        // What was written in the WhatsApp Business app takes its own path: nothing a customer message starts happens.
        if(($event['kind']??'')==='echo') {
            $this->store->withInboxLock($job,fn()=>$this->echoed($event,$phone));
            $this->store->inboxDone($job);return true;
        }
        if(in_array($event['kind']??'',['echo_revoke','echo_edit'],true)) { $this->changeEchoed($event,$job);return true; }
        if(($event['kind']??'')==='preference') {
            $this->store->withInboxLock($job,function() use($event,$phone):void{
                $contact=$this->store->contact($event['bsuid']??null,$phone);
                if(($event['value']??'')==='stop')$this->policy->suppress((int)$contact['id'],'marketing','webhook_preference');
            });
            $this->store->inboxDone($job);return true;
        }
        if(($event['kind']??'')!=='message'){$this->store->inboxDone($job);return true;}
        // Identity and message are written in one transaction that holds the inbox row: an erasure either ran first
        // (the lock finds no row and nothing is written) or waits for the commit and then removes what was written.
        $state=null;
        $held=$this->store->withInboxLock($job,function() use($event,$phone,$job,&$state):void{
            $contact=$this->store->contact($event['bsuid']??null,$phone,$event['name']??null,$event['username']??null);$conversation=$this->store->conversation((int)$contact['id']);
            // Context for whoever answers. A customer's message is never lost because of it.
            try{foreach($this->campaigns?->showInChat($conversation)??[] as $shown=>$wamid)$this->applyWaitingEdits($shown,(int)$contact['id'],$wamid);}catch(\Throwable $e){$this->store->audit('system','campaign.show_error','contact',(string)$contact['id'],['class'=>get_class($e)]);}
            $text=(string)($event['text']??''); $preference=$text!==''?$this->policy->handleInbound((int)$contact['id'],$text):null;
            $messageId=$this->store->addMessage($conversation,'in',(string)($event['type']??'unsupported'),$text===''?null:$text,'customer',$event['wamid']??null,$event['media']??null,null,'received',$this->receivedAt($event,$job));
            if($messageId>0)$this->store->queueMedia($messageId,(int)$contact['id'],(string)($event['type']??''),$event['media']??null);
            // A pending CSAT survey consumes the whole-message rating; no AI reply is needed.
            $rated=$this->satisfaction!==null&&$this->satisfaction->record((int)$conversation['id'],$text)!==null;
            $state=compact('contact','conversation','text','preference','rated','messageId');
        });
        if(!$held||$state===null)return true;
        ['contact'=>$contact,'conversation'=>$conversation,'text'=>$text,'preference'=>$preference]=$state;
        // A rating, STOP or a suppressed contact start nothing, but they still end the waits that a reply ends.
        $starts=!$state['rated']&&$preference===null&&!$this->policy->isSuppressed($contact,'all');
        $answered=$this->automate($conversation,$contact,(int)$state['messageId'],(string)($event['wamid']??''),$text,$starts);
        if($state['rated']){
            $this->store->inboxDone($job);
            return true;
        }
        if($this->workflows!==null&&$starts){
            // An automation may have answered, handed the chat to a person or closed it: then the AI stays quiet.
            $conversation=$this->store->conversationById((int)$conversation['id'])??$conversation;
            if($answered||$conversation['status']!=='open'){
                $this->store->inboxDone($job);
                return true;
            }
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
        return true;
    }

    /** Stores an app message once as outgoing; whoever wrote it holds the chat until it is returned to the AI. */
    private function echoed(array $event,?string $phone): void
    {
        $wamid=(string)($event['wamid']??'');
        if($this->namesTwoPeople($event)||$this->sentMessage($wamid)!==null||$this->queued($wamid)!==null)return;
        $contact=$this->store->contact($event['bsuid']??null,$phone);$conversation=$this->store->conversation((int)$contact['id']);
        $type=(string)($event['type']??'unsupported');$text=(string)($event['text']??'');
        $media=$event['media']??null;
        // Deleted before it got here: it shows as deleted, without its words or its file.
        if($this->store->wasRevoked([$contact['bsuid'],$contact['phone_hash'],$event['bsuid']??null,$event['phone_hash']??null],$wamid)){
            $type='revoked';$text='';$media=null;
        }
        $id=$this->store->addMessage($conversation,'out',$type,$text===''?null:$text,'phone',$wamid,$media,null,'sent');
        if($id===0)return;
        if($type==='revoked')$this->store->revokeMessage(['id'=>$id,'conversation_id'=>$conversation['id']]);
        else $this->store->queueMedia($id,(int)$contact['id'],$type,$media);
        // A paused chat stays paused.
        if($conversation['mode']==='ai')$this->store->setMode((int)$conversation['id'],'human',null,'system:phone');
        $this->store->holdForPhone($conversation);
        $this->applyWaitingEdits($id,(int)$contact['id'],$wamid);
    }

    /** Edits that arrived long before this original, oldest first. */
    private function applyWaitingEdits(int $id,int $contactId,string $wamid): void
    {
        $edits=array_filter($this->store->waitingEdits($wamid),fn(array $edit):bool=>$this->isRecipient($contactId,$edit));
        uasort($edits,static fn(array $a,array $b):int=>(int)($a['timestamp']??0)<=>(int)($b['timestamp']??0));
        foreach($edits as $row=>$edit){
            $message=$this->store->db->one('SELECT * FROM '.$this->store->db->table('messages').' WHERE id=?',[$id]);
            $this->store->editMessage($message,($edit['text']??null)===null?null:(string)$edit['text'],(int)($edit['timestamp']??0));
            $this->store->editApplied((int)$row);
        }
    }

    /**
     * A deletion or an edit made in the app. It may arrive before its original, so it is tried a few times; after that a
     * deletion is remembered and an edit keeps waiting in its receipt until the original arrives or retention removes it.
     */
    private function changeEchoed(array $event,array $job): void
    {
        $found=false;
        $this->store->withInboxLock($job,function() use($event,&$found):void{
            // The app names two different people: nothing is changed or remembered.
            if($this->namesTwoPeople($event)){$found=true;return;}
            $original=(string)($event['original']??'');
            $message=$this->sentMessage($original);
            if($message===null){
                if($event['kind']==='echo_revoke')$this->store->rememberRevoked([$event['bsuid']??null,$event['phone_hash']??null],$original);
                return;
            }
            $found=true;
            // Only in the chat of the person the app names.
            if(!$this->isRecipient((int)$message['contact_id'],$event))return;
            if($event['kind']==='echo_revoke')$this->store->revokeMessage($message);
            else $this->store->editMessage($message,($event['text']??null)===null?null:(string)$event['text'],(int)($event['timestamp']??0));
        });
        // After the commit: a delete that is rolled back keeps its file.
        if($event['kind']==='echo_revoke')MediaLibrary::fromWordPress($this->store)->purgeRevoked();
        if(!$found&&(int)$job['attempts']<self::STATUS_MATCH_ATTEMPTS){$this->store->inboxFail($job,'echo_original_unmatched');return;}
        if(!$found&&$event['kind']==='echo_edit'){$this->store->inboxAwaitOriginal($job);return;}
        $this->store->inboxDone($job);
    }

    private function isRecipient(int $contactId,array $event): bool
    {
        $contact=$this->store->contactById($contactId);
        if($contact===null||$this->namesTwoPeople($event))return false;
        foreach(['bsuid','phone_hash'] as $id)if(($event[$id]??null)!==null&&$event[$id]===$contact[$id])return true;
        return false;
    }

    /** True when the BSUID and the phone of one event belong to two different contacts. */
    private function namesTwoPeople(array $event): bool
    {
        $db=$this->store->db;$found=[];
        foreach(['bsuid','phone_hash'] as $column){
            if(($event[$column]??null)===null)continue;
            $row=$db->one('SELECT id FROM '.$db->table('contacts')." WHERE $column=?",[$event[$column]]);
            if($row!==null)$found[(int)$row['id']]=true;
        }
        return count($found)>1;
    }

    /** The outgoing message with this WhatsApp id, whether it was written in the app or sent from Bakatá. */
    private function sentMessage(string $wamid): ?array
    {
        $db=$this->store->db;$find=static fn(string $column,mixed $value):?array=>$db->one('SELECT * FROM '.$db->table('messages')." WHERE $column=? AND direction=?",[$value,'out']);
        if($wamid==='')return null;
        if(($message=$find('wamid',$wamid))!==null)return $message;
        $sent=$this->queued($wamid);
        if($sent===null)return null;
        // An automatic answer keeps its message as the draft with the same receipt.
        return $find('outbox_id',(int)$sent['id'])??(str_starts_with((string)$sent['intent_key'],'reply:')?$find('wamid','suggested.'.substr((string)$sent['intent_key'],6)):null);
    }

    private function queued(string $wamid): ?array
    {
        $db=$this->store->db;
        return $db->one('SELECT id,intent_key FROM '.$db->table('outbox').' WHERE wamid=?',[$wamid]);
    }

    /** Runs the operator's automations for a stored message. A failure is audited and never breaks the inbound job. */
    private function automate(array $conversation,array $contact,int $messageId,string $wamid,string $text,bool $starts): bool
    {
        if($this->workflows===null)return false;
        try{
            // A retried job finds its message already stored; the run key keeps the automation from firing twice.
            if($messageId===0&&$wamid!=='')$messageId=(int)($this->store->db->one('SELECT id FROM '.$this->store->db->table('messages').' WHERE wamid=?',[$wamid])['id']??0);
            return $messageId>0&&$this->workflows->onMessage($conversation,$this->store->contactById((int)$contact['id'])??$contact,$messageId,$text,$starts);
        }catch(\Throwable $e){
            $this->store->audit('system','workflow.error','conversation',(string)$conversation['id'],['class'=>get_class($e)]);
            return false;
        }
    }

    /**
     * Persists the agent answer as a suggested draft. An outbox intent is
     * created only when auto_reply is explicitly enabled; sending still
     * requires every Dispatcher gate. Preference keywords get no AI reply.
     */
    private function maybeReply(array $conversation,array $contact,array $event,array $job,string $text,?string $preference): void
    {
        $type=(string)($event['type']??'text');$mute=$text===''&&!in_array($type,['audio','image','video','document','location','contacts'],true);
        if($this->agent===null||($conversation['mode']??'ai')!=='ai'||$mute||$preference!==null
            ||$this->policy->isSuppressed($contact,'all'))return;
        try{
            // Contact stays in-process for identity checks; it is never persisted by the agent.
            // A transcribed audio is read as text; what cannot be read is named by its type.
            $type=$text!==''&&(string)($event['text']??'')===''?'text':$type;$reply=$this->agent->respond(['conversation_id'=>(int)$conversation['id'],'contact'=>$contact,'type'=>$type,'ad'=>(string)($event['ad']??'')],$text!==''?$text:'['.$type.']',[]);$handoff=(string)($reply['handoff']??'');
            $body=mb_substr(trim((string)($reply['text']??'')),0,2000);
            if($body==='')return;
            // Synthetic receipt: reprocessing the same inbound event cannot duplicate the draft.
            $receipt=hash('sha256','reply:'.(string)($event['wamid']??$job['event_key']));
            // Persisted under the same row lock: nothing is written for a job whose data was erased meanwhile.
            $answered=false;$this->store->withInboxLock($job,function() use($conversation,$contact,$body,$receipt,$handoff,&$answered):void{
                // Who took the chat meanwhile keeps it, and nothing else is written in it.
                $db=$this->store->db;$now=$db->one('SELECT mode FROM '.$db->table('conversations').' WHERE id=?'.($db->driver()==='sqlite'?'':' FOR UPDATE'),[(int)$conversation['id']]);
                if(($now['mode']??'')!=='ai')return;$answered=true;
                if($handoff!==''){$this->store->setMode((int)$conversation['id'],'human',null,'system:assistant');$this->store->audit('system:assistant','handoff','conversation',(string)$conversation['id'],['reason'=>$handoff]);}
                $this->store->addMessage($conversation,'out','text',$body,'agent','suggested.'.$receipt,null,null,'suggested');
                if($this->config->get('auto_reply')===true){
                    if(LoopGuard::tripped($this->store,$conversation)){
                        LoopGuard::handOff($this->store,(int)$conversation['id']);
                        return;
                    }
                    $this->store->enqueue('reply:'.$receipt,(int)$contact['id'],'service','text',
                        ['messaging_product'=>'whatsapp','recipient_type'=>'individual','type'=>'text',
                            'text'=>['preview_url'=>false,'body'=>$body]],'agent',null,(int)$conversation['id']);
                }
            });
            if($answered&&$handoff!==''&&function_exists('do_action'))do_action('bakata_bcc_handoff',(int)$conversation['id'],$handoff);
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
        if(function_exists('add_filter'))add_filter('rest_pre_serve_request',[self::class,'servePlain'],10,4);
    }

    /**
     * Meta verifies the webhook by expecting its challenge echoed back as the bare response body. WordPress REST would
     * JSON-encode the string ("123" with quotes) and the verification would always fail, so a successful GET handshake
     * is written out as text/plain. Only a token-shaped challenge on this route is ever echoed.
     */
    public static function servePlain(mixed $served,mixed $result,mixed $request,mixed $server=null): mixed
    {
        if($served===true||!is_object($result)||!is_object($request)||!method_exists($result,'get_data')||!method_exists($request,'get_route'))return $served;
        if($request->get_route()!=='/bakata-bcc/v1/webhook'||strtoupper((string)$request->get_method())!=='GET'||(int)$result->get_status()!==200)return $served;
        $challenge=$result->get_data();
        if(!is_string($challenge)||preg_match('/\A[A-Za-z0-9_-]{1,128}\z/',$challenge)!==1)return $served;
        if(!headers_sent()){header('Content-Type: text/plain; charset=utf-8');header('X-Content-Type-Options: nosniff');}
        echo $challenge;
        return true;
    }
    public function webhook(object $request): object
    {
        $method=strtoupper((string)($request->get_method()??'GET'));
        if($method==='GET'){$challenge=WebhookSecurity::handshake((string)$request->get_param('hub_mode'),(string)$request->get_param('hub_verify_token'),(string)$request->get_param('hub_challenge'),$this->config->secret('VERIFY_TOKEN'));return $challenge===null?new \WP_Error('bcc_verify','Forbidden',['status'=>403]):new \WP_REST_Response($challenge,200);}
        $raw=(string)$request->get_body();$sig=$request->get_header('x-hub-signature-256');if(!WebhookSecurity::validSignature($raw,$sig,$this->config->secret('APP_SECRET')))return new \WP_Error('bcc_signature','Forbidden',['status'=>403]);
        try{$events=EventNormalizer::normalize($raw);$accepted=0;foreach($events as $e)$accepted+=(int)$this->processor->accept($e);return new \WP_REST_Response(['received'=>true,'accepted'=>$accepted],200);}catch(\Throwable $e){return new \WP_Error('bcc_payload','Invalid webhook',['status'=>400]);}
    }
}
