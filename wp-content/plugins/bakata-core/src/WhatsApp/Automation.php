<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

final class ToolRegistry
{
    private const TOOLS=['catalog','price','stock','order','policy','shipping','checkout'];
    public function __construct(private Config $config){}
    public function call(string $tool,array $args,callable $resolver): array
    { if(!in_array($tool,self::TOOLS,true))return ['ok'=>false,'error'=>'tool_not_allowed'];if(in_array($tool,['order','checkout'],true)&&!$this->config->orderWritesAllowed())return ['ok'=>false,'error'=>'commercial_effect_disabled'];$r=$resolver($tool,$args);return is_array($r)?['ok'=>true,'data'=>$r]:['ok'=>false,'error'=>'unknown']; }
    public function names():array{return self::TOOLS;}
}
final class ConversationContext
{ public function __construct(private Store $store){}public function build(int $id,int $limit=20):array{return ['conversation_id'=>$id,'messages'=>array_map(static fn($r)=>['direction'=>$r['direction'],'type'=>$r['type'],'body'=>$r['body'],'status'=>$r['status']],$this->store->history($id,$limit)),'facts'=>[]];} }

/**
 * Token-bounded context for optional AI calls: newest messages win, older
 * ones collapse into counts, and emails/phones are redacted before leaving
 * the store. No message is sent anywhere by this class.
 */
final class ContextWindow
{
    public function __construct(private Store $store,private int $maxChars=4000)
    { $this->maxChars=max(200,min(32000,$maxChars)); }

    /** @return array{conversation_id:int,messages:list<array<string,mixed>>,omitted:array<string,mixed>,estimated_chars:int} */
    public function build(int $conversationId,int $limit=40): array
    {
        $rows=$this->store->history($conversationId,max(1,min(200,$limit)));
        $kept=[];$omittedIn=0;$omittedOut=0;$types=[];$budget=$this->maxChars;
        foreach(array_reverse($rows) as $row){
            $direction=(string)$row['direction'];
            $type=mb_substr((string)$row['type'],0,20);
            $body=self::redact(mb_substr((string)($row['body']??''),0,1000));
            $cost=mb_strlen($body)+64;
            if($cost>$budget){
                if($direction==='in')$omittedIn++;else $omittedOut++;
                $types[$type]=($types[$type]??0)+1;
                continue;
            }
            $budget-=$cost;
            array_unshift($kept,['direction'=>$direction,'type'=>$type,'body'=>$body,'status'=>(string)$row['status']]);
        }
        ksort($types);
        return ['conversation_id'=>$conversationId,'messages'=>$kept,
            'omitted'=>['inbound'=>$omittedIn,'outbound'=>$omittedOut,'types'=>$types],
            'estimated_chars'=>$this->maxChars-$budget];
    }

    /** Redact emails and phone-like sequences while preserving order numbers. */
    public static function redact(string $text): string
    {
        $text=preg_replace('/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/u','[email]',$text)??$text;
        $text=preg_replace('/(\+\d[\d\s().-]{8,}\d)|(\b3\d{2}[\s.-]?\d{3}[\s.-]?\d{4}\b)/u','[phone]',$text)??$text;
        return $text;
    }
}
interface MediaInterpreter{public function transcribe(string $bytes,string $mime):?string;public function describe(string $bytes,string $mime):?string;}
final class DisabledMediaInterpreter implements MediaInterpreter{public function transcribe(string $bytes,string $mime):?string{return null;}public function describe(string $bytes,string $mime):?string{return null;}}
/**
 * CSAT over explicit standalone ratings. Stored in the existing key-value meta
 * table (no schema migration). A rating is recorded only for a conversation
 * with a pending survey, so ordinary numbers are never interpreted as scores.
 */
final class Satisfaction
{
    private const PENDING='csat_request:';
    private const RATING='csat_score:';

    private Clock $clock;

    public function __construct(private Store $store,?Clock $clock=null) { $this->clock=$clock??$store->clock; }

    private function now(): int { return $this->clock->now(); }

    public function request(int $conversationId): void
    {
        if($conversationId<=0)throw new \InvalidArgumentException('Invalid conversation.');
        $this->store->meta(self::PENDING.$conversationId,(string)$this->now());
    }

    /** @return int|null the recorded score, or null when ignored */
    public function record(int $conversationId,string $text): ?int
    {
        $score=self::parse($text);
        if($score===null||$this->store->meta(self::PENDING.$conversationId)===null)return null;
        $this->store->meta(self::RATING.$conversationId,Store::json(['score'=>$score,'at'=>$this->now(),'source'=>'inbound']));
        $this->store->db->exec('DELETE FROM '.$this->store->db->table('meta').' WHERE k=?',[self::PENDING.$conversationId]);
        $this->store->audit('customer','satisfaction.recorded','conversation',(string)$conversationId,['score'=>$score]);
        return $score;
    }

    /** Whole-message ratings only: 1..5 or one explicit word. */
    public static function parse(string $text): ?int
    {
        $value=mb_strtolower(trim(strip_tags($text)));
        if(preg_match('/\A([1-5])\z/u',$value,$m)===1)return (int)$m[1];
        return ['pésimo'=>1,'pesimo'=>1,'malo'=>2,'regular'=>3,'bueno'=>4,'excelente'=>5][$value]??null;
    }

    /** @return array{responses:int,average:?float,distribution:array<int,int>} */
    public function aggregate(int $since,int $until): array
    {
        $distribution=[1=>0,2=>0,3=>0,4=>0,5=>0];$sum=0;$responses=0;
        foreach($this->store->db->all('SELECT v FROM '.$this->store->db->table('meta').' WHERE k LIKE ?',[self::RATING.'%']) as $row){
            $data=Store::decode($row['v']??null);$score=(int)($data['score']??0);$at=(int)($data['at']??0);
            if($score<1||$score>5||$at<$since||$at>=$until)continue;
            $distribution[$score]++;$sum+=$score;$responses++;
        }
        return ['responses'=>$responses,'average'=>$responses>0?round($sum/$responses,2):null,'distribution'=>$distribution];
    }
}

final class Automations
{
    public function __construct(private Store $store,private Policy $policy,private Config $config,private ?Clock $clock=null){}
    public function upsertCart(string $key,?int $contactId,?int $userId,int $total,array $items):int
    {if(preg_match('/\A[a-f0-9]{8,64}\z/',$key)!==1||$total<0)throw new \InvalidArgumentException('Invalid cart.');$now=$this->clock?->now()??time();$r=$this->store->db->one('SELECT id FROM '.$this->store->db->table('carts').' WHERE cart_key=?',[$key]);$row=['cart_key'=>$key,'contact_id'=>$contactId,'wp_user_id'=>$userId,'total_minor'=>$total,'items'=>Store::json($items),'status'=>'active','updated_at'=>$now];if($r){$this->store->db->update('carts',$row,['id'=>(int)$r['id']]);return (int)$r['id'];}$row['created_at']=$now;return $this->store->db->insert('carts',$row);}
    public function recoveryPlan(int $limit=100):array
    {$now=$this->clock?->now()??time();$rows=$this->store->db->all('SELECT * FROM '.$this->store->db->table('carts').' WHERE status=? AND updated_at<? AND reminded_at IS NULL AND contact_id IS NOT NULL ORDER BY updated_at LIMIT '.max(1,min(500,$limit)),['active',$now-86400]);$out=[];foreach($rows as $r){$c=$this->store->contactById((int)$r['contact_id']);if($c&&$this->policy->hasConsent((int)$c['id'],'marketing')&&!$this->policy->isSuppressed($c,'marketing'))$out[]=['cart_id'=>(int)$r['id'],'contact_id'=>(int)$r['contact_id'],'total_minor'=>(int)$r['total_minor'],'items'=>Store::decode($r['items'])];}return $out;}
    public function markPlanned(int $id):void{$now=$this->clock?->now()??time();$this->store->db->update('carts',['status'=>'reminder_planned','reminded_at'=>$now,'updated_at'=>$now],['id'=>$id]);}
}
