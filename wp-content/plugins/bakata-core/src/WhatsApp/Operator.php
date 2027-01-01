<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;
require_once __DIR__.'/Media.php';

/**
 * Human-operator actions on the inbox, kept free of WordPress so they are testable.
 * The admin_post handlers only add capability and nonce checks and delegate here.
 * Nothing here talks to Meta: replies are queued and still pass every Dispatcher gate.
 */
final class Operator
{
    /** Meta's own maximum for a text message. */
    public const MAX_TEXT=4096;
    /** Meta's own limits for what can be sent as a photo or a video, and for its caption. */
    public const MAX_IMAGE=5*1024*1024;
    public const MAX_VIDEO=16*1024*1024;
    public const MAX_CAPTION=1024;
    /** Major brands of the MP4 files WhatsApp plays; QuickTime, 3GP, audio and HEIC share the container. */
    private const MP4_BRANDS=['isom','iso2','iso4','iso5','iso6','mp41','mp42','avc1','M4V ','MSNV','mmp4','dash'];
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
        [$conversation,$contact]=self::answerable($store,$conversationId);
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
     * Queues one photo or video from a human operator, under the same rules as `reply`. The type is read from the bytes.
     * The file is kept in the private store and the queued intent only names it.
     *
     * @throws \InvalidArgumentException empty_file, unsupported_type, damaged_file, image_too_large, video_too_large, caption_too_long,
     *                                   invalid_text (caption), conversation_not_found or contact_not_found
     * @throws \DomainException          closed, not_in_human_mode, outside_service_window, no_space or storage_failed
     * @return array<string,mixed>       the outbox row (the existing one on a repeated submit)
     */
    public static function sendMedia(Store $store,int $conversationId,string $bytes,string $caption,string $actor,?string $submissionId=null,?MediaLibrary $library=null): array
    {
        $caption=trim($caption);
        if(!mb_check_encoding($caption,'UTF-8'))throw new \InvalidArgumentException('invalid_text');
        if(mb_strlen($caption)>self::MAX_CAPTION)throw new \InvalidArgumentException('caption_too_long');
        if($bytes==='')throw new \InvalidArgumentException('empty_file');
        $mime=match(true){
            str_starts_with($bytes,"\xFF\xD8\xFF")=>'image/jpeg',
            str_starts_with($bytes,"\x89PNG\r\n\x1a\n")=>'image/png',
            substr($bytes,4,4)==='ftyp'&&in_array(substr($bytes,8,4),self::MP4_BRANDS,true)=>'video/mp4',
            default=>throw new \InvalidArgumentException('unsupported_type'),
        };
        $kind=$mime==='video/mp4'?'video':'image';
        if(strlen($bytes)>($kind==='video'?self::MAX_VIDEO:self::MAX_IMAGE))throw new \InvalidArgumentException($kind.'_too_large');
        if(!self::complete($bytes,$mime))throw new \InvalidArgumentException('damaged_file');
        [$conversation,$contact]=self::answerable($store,$conversationId);
        $digest=hash('sha256',hash('sha256',$bytes)."\0".$caption);
        $key=$submissionId!==null&&preg_match('/\A[a-f0-9]{16,64}\z/',$submissionId)===1
            ? 'media:'.$conversationId.':'.$submissionId.':'.substr($digest,0,16)
            : 'media:'.$conversationId.':'.$digest.':'.intdiv($store->clock->now(),30);
        // A repeated submit never writes the file again.
        $queued=$store->db->one('SELECT * FROM '.$store->db->table('outbox').' WHERE intent_key=?',[$key]);
        if($queued!==null)return $queued+['created'=>false];
        $library??=MediaLibrary::fromWordPress($store);
        try{$kept=$library->keep($bytes);}
        catch(MediaStorageException){throw new \DomainException('storage_failed');}
        if($kept===null)throw new \DomainException('no_space');
        try{
            $row=$store->db->transaction(function()use($store,$library,$key,$conversation,$contact,$conversationId,$kind,$mime,$caption,$bytes,$kept,$actor):array{
                $row=$store->enqueue($key,(int)$contact['id'],'service',$kind,
                    ['messaging_product'=>'whatsapp','recipient_type'=>'individual','type'=>$kind,$kind=>$caption===''?[]:['caption'=>$caption],'_file'=>$kept['file'],'_mime'=>$mime],
                    'human',null,$conversationId);
                if($row['created']!==true)return $row;
                $message=$store->addMessage($conversation,'out',$kind,$caption===''?null:$caption,'human',null,null,(int)$row['id'],'queued');
                $library->record($message,(int)$contact['id'],$kept['file'],$mime,strlen($bytes),$kept['sha256']);
                $store->audit($actor,'conversation.reply','conversation',(string)$conversationId,['outbox_id'=>(int)$row['id']]);
                return $row;
            });
        }catch(\Throwable $e){
            $library->remove([$kept['file']]);
            throw $e;
        }
        if($row['created']!==true)$library->remove([$kept['file']]); // the same form arrived twice at once
        return $row;
    }

    /** Whether the file's own structure reaches its end, so a cut transfer is not sent. Reads headers only. */
    private static function complete(string $bytes,string $mime): bool
    {
        $size=strlen($bytes);
        if($mime==='image/jpeg'){
            // Skip header segments (an EXIF thumbnail has its own end marker), then look for the end after the scan starts.
            for($at=2;$at+4<=$size&&$bytes[$at]==="\xFF";){
                $marker=ord($bytes[$at+1]);
                if($marker===0xDA)return strpos($bytes,"\xFF\xD9",$at+2)!==false; // phones may append data after it
                $at+=match(true){$marker===0xFF=>1,$marker===0x01||($marker>=0xD0&&$marker<=0xD7)=>2,default=>2+unpack('n',$bytes,$at+2)[1]};
            }
            return false;
        }
        if($mime==='image/png'){
            for($at=8;$at+12<=$size;$at+=12+$length){
                $length=unpack('N',$bytes,$at)[1];
                if(substr($bytes,$at+4,4)==='IEND')return $length===0;
            }
            return false;
        }
        $moov=false;
        for($at=0;$at+8<=$size;$at+=$length){
            $length=unpack('N',$bytes,$at)[1];$header=8;
            if($length===1&&$at+16<=$size){$length=unpack('J',$bytes,$at+8)[1];$header=16;}
            elseif($length===0)$length=$size-$at; // the last box runs to the end of the file
            if($length<$header||$length>$size-$at)return false;
            $moov=$moov||substr($bytes,$at+4,4)==='moov';
        }
        return $moov&&$at===$size;
    }

    /** The open chat a person attends, with its customer, while free-form messages are still allowed. @return array{0:array,1:array} */
    private static function answerable(Store $store,int $conversationId): array
    {
        $conversation=$store->conversationById($conversationId)??throw new \InvalidArgumentException('conversation_not_found');
        if(($conversation['status']??'')!=='open')throw new \DomainException('closed');
        if(($conversation['mode']??'')!=='human')throw new \DomainException('not_in_human_mode');
        $contact=$store->contactById((int)$conversation['contact_id'])??throw new \InvalidArgumentException('contact_not_found');
        $last=(int)($contact['last_inbound_at']??0);
        if($last<=0||$store->clock->now()-$last>=Dispatcher::SERVICE_WINDOW_SECONDS)throw new \DomainException('outside_service_window');
        return [$conversation,$contact];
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
