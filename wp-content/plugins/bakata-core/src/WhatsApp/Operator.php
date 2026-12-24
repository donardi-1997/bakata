<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/**
 * Human-operator actions on the inbox, kept free of WordPress so they are testable.
 * The admin_post handlers only add capability and nonce checks and delegate here.
 * Nothing here talks to Meta: replies are queued and still pass every Dispatcher gate.
 */
final class Operator
{
    /** Meta's own maximum for a text message. */
    public const MAX_TEXT=4096;
    private const RESOLUTIONS=['confirmed_sent','not_sent','resend'];

    /**
     * Queues a free-form reply from a human operator.
     *
     * @throws \InvalidArgumentException invalid conversation or text
     * @param ?string $submissionId one-time token rendered with the form: resubmitting the same form (double click,
     *                              refresh) resolves to the same intent, a fresh form is a new message. Without a valid
     *                              token the idempotency falls back to a coarse 30 s bucket.
     * @throws \DomainException          conversation not in human mode, or outside the 24h service window
     * @return array<string,mixed>       the outbox row (the existing one on a repeated submit)
     */
    public static function reply(Store $store,int $conversationId,string $text,string $actor,?string $submissionId=null): array
    {
        $body=trim($text);
        // Malformed UTF-8 would otherwise surface later as a fatal JsonException while the intent is encoded.
        if($body===''||!mb_check_encoding($body,'UTF-8')||mb_strlen($body)>self::MAX_TEXT)throw new \InvalidArgumentException('invalid_text');
        $conversation=$store->conversationById($conversationId)??throw new \InvalidArgumentException('conversation_not_found');
        if(($conversation['status']??'')!=='open')throw new \DomainException('closed');
        if(($conversation['mode']??'')!=='human')throw new \DomainException('not_in_human_mode');
        $contact=$store->contactById((int)$conversation['contact_id'])??throw new \InvalidArgumentException('contact_not_found');
        $last=(int)($contact['last_inbound_at']??0);
        if($last<=0||$store->clock->now()-$last>=Dispatcher::SERVICE_WINDOW_SECONDS)throw new \DomainException('outside_service_window');
        $digest=hash('sha256',$body);
        $key=$submissionId!==null&&preg_match('/\A[a-f0-9]{16,64}\z/',$submissionId)===1
            ? 'human:'.$conversationId.':'.$submissionId.':'.substr($digest,0,16)
            : 'human:'.$conversationId.':'.$digest.':'.intdiv($store->clock->now(),30);
        $row=$store->enqueue($key,(int)$contact['id'],'service','text',
            ['messaging_product'=>'whatsapp','recipient_type'=>'individual','type'=>'text','text'=>['preview_url'=>false,'body'=>$body]],
            'human',null,$conversationId);
        if($row['created']===true){
            $store->addMessage($conversation,'out','text',$body,'human',null,null,(int)$row['id'],'queued');
            $store->audit($actor,'conversation.reply','conversation',(string)$conversationId,['outbox_id'=>(int)$row['id']]);
        }
        return $row;
    }

    /**
     * Settles an outbox row whose send outcome is unknown. Only an explicit operator decision resends.
     * Returns false when the row is not (or no longer) ambiguous.
     */
    public static function resolveAmbiguous(Store $store,int $outboxId,string $resolution,string $actor): bool
    {
        if(!in_array($resolution,self::RESOLUTIONS,true))throw new \InvalidArgumentException('invalid_resolution');
        $now=$store->clock->now();
        $set=match($resolution){
            'confirmed_sent'=>['status'=>'sent','error'=>null],
            'not_sent'=>['status'=>'failed','error'=>'operator_not_sent'],
            'resend'=>['status'=>'queued','error'=>null,'attempts'=>0,'next_attempt_at'=>$now,'locked_until'=>0],
        };
        $set['updated_at']=$now;
        // Only a resend starts a new attempt: a fresh lock token fences out any worker still holding the old claim and
        // separates its delivery receipts from the new attempt. "Arrived"/"not sent" keep the attempt identity.
        if($resolution==='resend')$set['lock_token']=bin2hex(random_bytes(16));
        $cols=array_keys($set);
        $changed=$store->db->exec('UPDATE '.$store->db->table('outbox').' SET '.implode(',',array_map(static fn($c)=>$c.'=?',$cols)).' WHERE id=? AND status=?',
            [...array_values($set),$outboxId,'ambiguous'])===1;
        if($changed)$store->audit($actor,'outbox.resolved','outbox',(string)$outboxId,['resolution'=>$resolution]);
        return $changed;
    }
}
