<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/** Read model of the operator inbox: who is waiting, what was really sent and what is only a draft. */
final class Inbox
{
    public const PAGE=50;
    /** The list on screen grows up to here; from there on it goes page by page. */
    public const LONGEST=200;
    public const SEGMENTS=['waiting','unread','mine','ai'];

    public function __construct(private Store $store) {}

    private function t(string $name): string { return $this->store->db->table($name); }

    /** SQL condition for conversation alias `c`: open, and the customer's last message has no effective answer yet. */
    public static function waitingSql(Db $db): string
    {
        $messages=$db->table('messages');$outbox=$db->table('outbox');$dead="('failed','blocked','cancelled')";
        return "c.status='open' AND EXISTS(SELECT 1 FROM $messages i WHERE i.conversation_id=c.id AND i.direction='in'"
            ." AND NOT EXISTS(SELECT 1 FROM $messages n WHERE n.conversation_id=c.id AND n.direction='in' AND n.id>i.id)"
            // A draft is not an answer, and neither is a message that was blocked or failed.
            ." AND NOT EXISTS(SELECT 1 FROM $messages r LEFT JOIN $outbox o ON o.id=r.outbox_id WHERE r.conversation_id=c.id AND r.direction='out' AND r.id>i.id"
            ." AND r.status<>'suggested' AND COALESCE(o.status,r.status) NOT IN $dead)"
            // Auto-replies keep their message as a draft: the queue row with the same receipt says whether it really left.
            ." AND NOT EXISTS(SELECT 1 FROM $messages r JOIN $outbox a ON a.intent_key=".self::receiptSql($db,'r')." WHERE r.conversation_id=c.id AND r.direction='out' AND r.id>i.id AND r.status='suggested' AND a.status NOT IN $dead))";
    }

    /** Key in the queue of the automatic answer kept as this draft. */
    private static function receiptSql(Db $db,string $message): string
    { return $db->driver()==='mysql'?"CONCAT('reply:',SUBSTR($message.wamid,11))":"'reply:'||SUBSTR($message.wamid,11)"; }

    /** Text as it is, for LIKE with ESCAPE '!'. */
    private static function literal(string $text): string { return strtr($text,['!'=>'!!','%'=>'!%','_'=>'!_']); }

    /** Quick filters of the open chats. @return array{all:int,waiting:int,unread:int,mine:int,ai:int} */
    public function counts(int $userId): array
    {
        $sum=static fn(string $condition):string=>"SUM(CASE WHEN $condition THEN 1 ELSE 0 END)";
        $row=$this->store->db->one('SELECT COUNT(*) total,'.$sum(self::waitingSql($this->store->db)).' waiting,'.$sum('c.unread>0').' unread,'.$sum('c.assigned_to=?').' mine,'.$sum("c.mode='ai'").' ai FROM '
            .$this->t('conversations').' c WHERE c.status=?',[$userId,'open'])??[];
        return ['all'=>(int)($row['total']??0),'waiting'=>(int)($row['waiting']??0),'unread'=>(int)($row['unread']??0),'mine'=>(int)($row['mine']??0),'ai'=>(int)($row['ai']??0)];
    }

    /**
     * @param array{segment?:string,status?:string,mode?:string,tag?:string,q?:string} $filters
     * @param ?string $after the "next" of a previous page, to go on from its last chat
     * @return array{rows:list<array>,more:bool,next:?string} open chats, or also closed ones when searching
     */
    public function rows(array $filters,int $userId,int $limit=self::PAGE,?string $after=null): array
    {
        $f=$filters+['segment'=>'','status'=>'','mode'=>'','tag'=>'','q'=>''];$where=[];$params=[];$limit=max(1,min(1000,$limit));
        if(in_array($f['status'],['open','closed'],true)){$where[]='c.status=?';$params[]=$f['status'];}
        elseif($f['q']===''&&$f['tag']===''){$where[]='c.status=?';$params[]='open';}
        if(in_array($f['mode'],['ai','human','paused'],true)){$where[]='c.mode=?';$params[]=$f['mode'];}
        if($f['segment']==='waiting')$where[]=self::waitingSql($this->store->db);
        if($f['segment']==='unread')$where[]='c.unread>0';
        if($f['segment']==='ai')$where[]="c.mode='ai'";
        if($f['segment']==='mine'){$where[]='c.assigned_to=?';$params[]=$userId;}
        if($f['tag']!==''){$tag=self::literal($f['tag']);$where[]="(ct.tags=? OR ct.tags LIKE ? ESCAPE '!' OR ct.tags LIKE ? ESCAPE '!' OR ct.tags LIKE ? ESCAPE '!')";array_push($params,$f['tag'],$tag.',%','%,'.$tag,'%,'.$tag.',%');}
        if($f['q']!==''){
            $like='%'.self::literal($f['q']).'%';array_push($params,$like,$like,$like,$like,$like);
            $clause=implode(' OR ',array_map(static fn(string $c):string=>"$c LIKE ? ESCAPE '!'",['c.last_preview','ct.name','ct.username','ct.tags','ct.phone_last4']));
            if(ctype_digit($f['q'])){$clause.=' OR c.id=?';$params[]=(int)$f['q'];}
            $where[]="($clause)";
        }
        if($after!==null&&preg_match('/\A(\d{1,12})-(\d{1,12})\z/',$after,$at)===1){$where[]='(c.last_message_at<? OR (c.last_message_at=? AND c.id<?))';array_push($params,(int)$at[1],(int)$at[1],(int)$at[2]);}
        $rows=$this->store->db->all('SELECT c.*,ct.name,ct.username,ct.bsuid,ct.phone_last4,ct.tags,ct.last_inbound_at,CASE WHEN '.self::waitingSql($this->store->db).' THEN 1 ELSE 0 END waiting FROM '
            .$this->t('conversations').' c JOIN '.$this->t('contacts').' ct ON ct.id=c.contact_id'.($where===[]?'':' WHERE '.implode(' AND ',$where)).' ORDER BY c.last_message_at DESC,c.id DESC LIMIT '.($limit+1),$params);
        $more=count($rows)>$limit;$rows=array_slice($rows,0,$limit);$last=end($rows);
        $latest=$this->latest(array_map(static fn(array $r):int=>(int)$r['id'],$rows));
        return ['rows'=>array_map(static function(array $row) use($latest):array{
            // A draft that auto-reply really queued counts as a message; a plain draft is only announced.
            ['sent'=>$message,'auto'=>$auto,'draft'=>$draft]=($latest[(int)$row['id']]??[])+['sent'=>null,'auto'=>null,'draft'=>null];
            if($auto!==null&&(int)$auto['id']>(int)($message['id']??0))$message=$auto;
            $row['waiting']=(int)$row['waiting']===1;$row['preview']=$message;
            $row['draft']=$draft!==null&&(int)$draft['id']>(int)($message['id']??0);
            return $row;
        },$rows),'more'=>$more,'next'=>$more?(int)$last['last_message_at'].'-'.(int)$last['id']:null];
    }

    /** Last message, last automatic answer that was queued and last plain draft of each chat. @param list<int> $ids */
    private function latest(array $ids): array
    {
        if($ids===[])return [];
        $out=[];$marks=implode(',',array_fill(0,count($ids),'?'));
        $queued='EXISTS(SELECT 1 FROM '.$this->t('outbox').' a WHERE a.intent_key='.self::receiptSql($this->store->db,'x').')';
        foreach(['sent'=>"x.status<>'suggested'",'auto'=>"x.status='suggested' AND $queued",'draft'=>"x.status='suggested' AND NOT $queued"] as $key=>$kind){
            $rows=$this->store->db->all($this->messageSql().' WHERE m.id IN (SELECT MAX(x.id) FROM '.$this->t('messages')." x WHERE x.conversation_id IN ($marks) AND $kind GROUP BY x.conversation_id)",$ids);
            foreach($this->resolve($rows) as $row)$out[(int)$row['conversation_id']][$key]=$row;
        }
        return $out;
    }

    private function messageSql(): string
    {
        return 'SELECT m.id,m.conversation_id,m.direction,m.type,m.body,m.author,m.status,m.wamid,m.outbox_id,m.created_at,m.media media_meta,o.status outbox_status,o.error outbox_error,o.next_attempt_at,f.status media_status,f.file media_file,f.mime media_mime,f.attempts media_attempts FROM '
            .$this->t('messages').' m LEFT JOIN '.$this->t('outbox').' o ON o.id=m.outbox_id LEFT JOIN '.$this->t('media_files').' f ON f.message_id=m.id';
    }

    /** Adds the real delivery state of outgoing messages: the queue row knows it, the message row does not always. */
    private function resolve(array $rows): array
    {
        $keys=[];
        foreach($rows as $row)if($row['status']==='suggested')$keys[]='reply:'.substr((string)$row['wamid'],10);
        $queued=[];
        if($keys!==[])foreach($this->store->db->all('SELECT intent_key,status,error,next_attempt_at FROM '.$this->t('outbox').' WHERE intent_key IN ('.implode(',',array_fill(0,count($keys),'?')).')',$keys) as $row)$queued[$row['intent_key']]=$row;
        $files=MediaLibrary::fromWordPress($this->store);
        return array_map(static function(array $row) use($queued,$files):array{
            if($row['media_status']==='stored'&&$files->gone((string)$row['media_file'],(int)$row['created_at']))$row['media_status']='unavailable';
            $row['edited']=isset(Store::decode($row['media_meta'])['edited']);unset($row['media_meta']);
            $row['delivery']=null;
            // Sent from the phone: WhatsApp tells us nothing about its delivery.
            if($row['direction']!=='out'||$row['author']==='phone')return $row;
            $auto=$row['status']==='suggested'?($queued['reply:'.substr((string)$row['wamid'],10)]??null):null;
            $row['delivery']=$row['status']==='suggested'
                ?['state'=>$auto['status']??'draft','error'=>$auto['error']??null,'next_attempt_at'=>(int)($auto['next_attempt_at']??0)]
                :['state'=>$row['outbox_status']??$row['status'],'error'=>$row['outbox_error'],'next_attempt_at'=>(int)($row['next_attempt_at']??0)];
            return $row;
        },$rows);
    }

    /** Why a chat waits for a person: only while nobody has changed who attends it since. */
    public function waitsFor(int $conversationId): string
    {
        $row=$this->store->db->one('SELECT action,detail FROM '.$this->store->db->table('audit').' WHERE object_type=? AND object_id=? AND action IN (?,?,?) ORDER BY id DESC LIMIT 1',['conversation',(string)$conversationId,'conversation.mode','handoff','automation.loop_stopped']);
        return match($row['action']??''){'handoff'=>Assistant::REASONS[(string)(Store::decode((string)$row['detail'])['reason']??'')]??'','automation.loop_stopped'=>'hubo muchas respuestas automáticas seguidas',default=>''};
    }

    /** Latest messages in reading order. @return array{messages:list<array>,older:bool} */
    public function thread(int $conversationId,int $limit=self::PAGE,?int $before=null): array
    {
        $limit=max(1,min(500,$limit));
        $rows=$this->store->db->all($this->messageSql().' WHERE m.conversation_id=? AND m.id<? ORDER BY m.id DESC LIMIT '.($limit+1),[$conversationId,$before??PHP_INT_MAX]);
        $older=count($rows)>$limit;
        return ['messages'=>$this->resolve(array_reverse(array_slice($rows,0,$limit))),'older'=>$older];
    }

    /** Messages up to the last one the operator saw are read; what arrived meanwhile stays unread, and a late notice takes nothing back. */
    public function markRead(int $conversationId,int $lastSeenId): void
    {
        $left='(SELECT COUNT(*) FROM '.$this->t('messages').' m WHERE m.conversation_id=? AND m.direction=? AND m.id>?)';$at=[$conversationId,'in',$lastSeenId];
        $this->store->db->exec('UPDATE '.$this->t('conversations').' SET unread='.$left.' WHERE id=? AND unread>'.$left,[...$at,$conversationId,...$at]);
    }

    /** The waiting chat whose 24 h window closes first; otherwise the latest waiting one. */
    public function mostUrgent(): ?int
    {
        $sql='SELECT c.id FROM '.$this->t('conversations').' c JOIN '.$this->t('contacts').' ct ON ct.id=c.contact_id WHERE '.self::waitingSql($this->store->db);
        $row=$this->store->db->one($sql.' AND ct.last_inbound_at>? ORDER BY ct.last_inbound_at LIMIT 1',[$this->store->clock->now()-Dispatcher::SERVICE_WINDOW_SECONDS])
            ??$this->store->db->one($sql.' ORDER BY c.last_message_at DESC LIMIT 1');
        return $row===null?null:(int)$row['id'];
    }
}
