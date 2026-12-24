<?php
declare(strict_types=1);

namespace Bakata\Core\WhatsApp;

/** Colombian contact policy: consent, suppression, customer-service window and frequency limits. */
final class Policy
{
    /** Whole messages, compared without accents or punctuation. The buttons of the templates send their own text. */
    public const STOP_WORDS=['stop','baja','dar de baja','darme de baja','dame de baja','quiero darme de baja','cancelar','cancel','cancelar suscripcion','no quiero','no mas','no mas ofertas','no quiero ofertas','no quiero mas ofertas',
        'no quiero recibir ofertas','dejar de recibir ofertas','desuscribir','desuscribirme','unsubscribe','detener','detener promociones','stop promotions'];
    /** Never words of an ordinary chat: "sí quiero" answers "¿te lo envío?" and is not a permission for offers. */
    public const RESUME_WORDS=['resume','reanudar','suscribir','suscribirme'];

    public function __construct(private Store $store, private Config $config, private Clock $clock) {}

    public function consent(int $contactId,string $purpose,bool $granted,string $source,array $evidence=[],string $actor='system'): int
    {
        if (!in_array($purpose,['marketing','utility','service','authentication'],true)) throw new \InvalidArgumentException('Invalid consent purpose.');
        $id=$this->store->db->insert('consents',['contact_id'=>$contactId,'purpose'=>$purpose,'granted'=>$granted?1:0,
            'source'=>mb_substr($source,0,32),'evidence'=>Store::json($evidence),'actor'=>mb_substr($actor,0,40),'created_at'=>$this->clock->now()]);
        $this->store->audit($actor,'consent.'.($granted?'grant':'revoke'),'contact',(string)$contactId,['purpose'=>$purpose,'source'=>$source]);
        return $id;
    }

    public function hasConsent(int $contactId,string $purpose): bool
    {
        $r=$this->store->db->one('SELECT granted FROM '.$this->store->db->table('consents').' WHERE contact_id=? AND purpose=? ORDER BY id DESC LIMIT 1',[$contactId,$purpose]);
        return $r!==null && (int)$r['granted']===1;
    }

    public function suppress(int $contactId,string $scope,string $reason='user_request'): void
    {
        if (!in_array($scope,['marketing','all'],true)) throw new \InvalidArgumentException('Invalid suppression scope.');
        $contact=$this->store->contactById($contactId); if($contact===null) throw new \InvalidArgumentException('Unknown contact.');
        $subjects=array_filter([$contact['phone_hash']??null,$contact['bsuid']??null]);
        foreach($subjects as $subject) $this->store->db->insert('suppression',['subject'=>$subject,'scope'=>$scope,'reason'=>mb_substr($reason,0,32),'created_at'=>$this->clock->now()],true);
        $this->consent($contactId,$scope==='all'?'service':'marketing',false,'suppression',['reason'=>$reason]);
    }

    public function isSuppressed(array $contact,string $purpose): bool
    {
        if($purpose==='service') return $this->isSuppressedScope($contact,'all');
        return $this->isSuppressedScope($contact,'all') || ($purpose==='marketing' && $this->isSuppressedScope($contact,'marketing'));
    }

    private function isSuppressedScope(array $contact,string $scope): bool
    {
        foreach(array_filter([$contact['phone_hash']??null,$contact['bsuid']??null]) as $subject)
            if($this->store->db->one('SELECT id FROM '.$this->store->db->table('suppression').' WHERE subject=? AND scope=?',[$subject,$scope])!==null) return true;
        return false;
    }

    private static function plain(string $text): string
    {
        $text=strtr(mb_strtolower(strip_tags($text),'UTF-8'),['á'=>'a','é'=>'e','í'=>'i','ó'=>'o','ú'=>'u','ü'=>'u']);
        return trim((string)preg_replace(['/[^\p{L}\p{N}\s]+/u','/\s+/u'],['',' '],$text));
    }

    public static function asksToStop(string $text): bool { return in_array(self::plain($text),self::STOP_WORDS,true); }

    /** STOP/BAJA is applied before any AI processing. */
    public function handleInbound(int $contactId,string $text): ?string
    {
        $normalized=self::plain($text);
        if(self::asksToStop($text)) { $this->suppress($contactId,'marketing','keyword:'.$normalized); return 'suppressed'; }
        if(in_array($normalized,self::RESUME_WORDS,true)&&preg_match('/[?¿]/u',$text)!==1) { // a question is not an answer
            $contact=$this->store->contactById($contactId);
            foreach(array_filter([$contact['phone_hash']??null,$contact['bsuid']??null]) as $subject)
                $this->store->db->exec('DELETE FROM '.$this->store->db->table('suppression').' WHERE subject=? AND scope=?',[$subject,'marketing']);
            $this->consent($contactId,'marketing',true,'user_keyword',['keyword'=>$normalized]); return 'resumed';
        }
        return null;
    }

    public function colombiaNow(): \DateTimeImmutable
    { return (new \DateTimeImmutable('@'.$this->clock->now()))->setTimezone(new \DateTimeZone('America/Bogota')); }

    /** Configurable window; defaults preserve Ley 2300/2023: Mon-Fri 07:00-19:00, Sat 08:00-15:00, no Sundays/holidays. */
    public function withinAttentionWindow(?\DateTimeImmutable $local=null): bool
    {
        if($this->config->get('attention_window')==='always')return true;
        $d=$local??$this->colombiaNow(); $weekday=(int)$d->format('N'); $hm=(int)$d->format('Hi');
        if($this->isHoliday($d)) return false;
        if($weekday===7)return false;
        [$start,$end]=$weekday===6
            ?[(string)$this->config->get('attention_saturday_start'),(string)$this->config->get('attention_saturday_end')]
            :[(string)$this->config->get('attention_start'),(string)$this->config->get('attention_end')];
        $from=Config::minutes($start);$to=Config::minutes($end);
        $minute=intdiv($hm,100)*60+$hm%100;
        return $minute>=$from&&$minute<$to;
    }

    public function isHoliday(\DateTimeImmutable $date): bool
    {
        $y=(int)$date->format('Y'); $key=$date->format('Y-m-d');
        $fixed=[sprintf('%04d-01-01',$y),sprintf('%04d-05-01',$y),sprintf('%04d-07-20',$y),sprintf('%04d-08-07',$y),sprintf('%04d-12-08',$y),sprintf('%04d-12-25',$y)];
        // Anonymous Gregorian computus; avoids the optional PHP calendar extension.
        $a=$y%19; $b=intdiv($y,100); $c=$y%100; $d=intdiv($b,4); $e=$b%4; $f=intdiv($b+8,25);
        $g=intdiv($b-$f+1,3); $h=(19*$a+$b-$d-$g+15)%30; $i=intdiv($c,4); $k=$c%4;
        $l=(32+2*$e+2*$i-$h-$k)%7; $m=intdiv($a+11*$h+22*$l,451);
        $month=intdiv($h+$l-7*$m+114,31); $day=(($h+$l-7*$m+114)%31)+1;
        $easter=new \DateTimeImmutable(sprintf('%04d-%02d-%02d',$y,$month,$day),new \DateTimeZone('UTC'));
        foreach([-3,-2,39,60] as $days) { $fixed[]=$easter->modify((string)$days.' days')->format('Y-m-d'); }
        foreach(['01-06','03-19','06-29','08-15','10-12','11-01'] as $md) {
            $candidate=new \DateTimeImmutable($y.'-'.$md,new \DateTimeZone('UTC'));
            while((int)$candidate->format('N')!==1) $candidate=$candidate->modify('+1 day');
            $fixed[]=$candidate->format('Y-m-d');
        }
        return in_array($key,$fixed,true);
    }

    /** @param int $exceptOutboxId the intent being evaluated, which must not count against its own frequency cap */
    public function canSend(array $contact,string $purpose,bool $insideServiceWindow=false,int $exceptOutboxId=0): array
    {
        if($this->config->killSwitch()) return [false,'kill_switch'];
        if($this->isSuppressed($contact,$purpose)) return [false,'suppressed'];
        if($purpose==='marketing' && !$this->hasConsent((int)$contact['id'],'marketing')) return [false,'no_consent'];
        if($purpose==='marketing' && !$this->withinAttentionWindow()) return [false,'outside_attention_window'];
        if($purpose!=='marketing' && !$insideServiceWindow && !$this->withinAttentionWindow()) return [false,'outside_attention_window'];
        if($purpose==='marketing') {
            $since=$this->clock->now()-((int)$this->config->get('marketing_per_contact_days')*86400);
            $r=$this->store->db->one('SELECT id FROM '.$this->store->db->table('outbox').' WHERE contact_id=? AND purpose=? AND created_at>=? AND status NOT IN (?,?,?) AND id<>? LIMIT 1',[(int)$contact['id'],'marketing',$since,'blocked','cancelled','failed',$exceptOutboxId]);
            if($r!==null) return [false,'frequency_cap'];
        }
        return [true,'allowed'];
    }
}

/**
 * Stops two bots from answering each other forever. It is not a message cap: it only looks at automatic answers to
 * one chat, and when it trips a person takes over that chat.
 */
final class LoopGuard
{
    public const MAX=15;
    public const WINDOW=600;

    public static function tripped(Store $store,array $conversation): bool
    {
        // Per customer: an automation that closes the chat after each answer would otherwise start the count again. What never left does not count.
        $row=$store->db->one('SELECT COUNT(*) n FROM '.$store->db->table('outbox').' WHERE contact_id=? AND source IN (?,?) AND created_at>? AND status NOT IN (?,?,?)',
            [(int)$conversation['contact_id'],'agent','workflow',$store->clock->now()-self::WINDOW,'failed','blocked','cancelled']);
        return (int)($row['n']??0)>=self::MAX;
    }

    /** From the hand-off until someone changes who attends the chat, nothing automatic answers in it. */
    public static function held(Store $store,array $conversation): bool
    { return $store->counter('loop:'.(int)$conversation['id'])>0; }

    public static function handOff(Store $store,int $conversationId): void
    {
        $store->setMode($conversationId,'human',null,'system:loop_guard');
        $store->bump('loop:'.$conversationId,90*86400);
        $store->audit('system:loop_guard','automation.loop_stopped','conversation',(string)$conversationId);
    }
}

/** Optional operator allowlist for outbound templates. Empty means no extra restriction. */
final class TemplateAllowlist
{
    public const OPTION='bakata_bcc_template_allowlist';
    public const MAX=200;
    /** @var list<string> */
    private array $entries;

    public function __construct(array $entries=[]) { $this->entries=self::normalize($entries); }

    public static function fromWordPress(): self
    {
        $stored=function_exists('get_option')?get_option(self::OPTION,[]):[];
        return new self(is_array($stored)?$stored:[]);
    }

    /** @return list<string> entries in `name:language` form */
    public static function normalize(array $entries): array
    {
        $out=[];
        foreach($entries as $entry){
            $entry=mb_strtolower(trim(strip_tags((string)$entry)));
            if(preg_match('/\A[a-z0-9_]{1,128}:[a-z]{2,3}(?:_[a-z]{2})?\z/',$entry)!==1)continue;
            if(!in_array($entry,$out,true))$out[]=$entry;
            if(count($out)>=self::MAX)break;
        }
        return $out;
    }

    /** @return list<string> */
    public function entries(): array { return $this->entries; }

    public function allowed(string $name,string $language): bool
    {
        return $this->entries===[]||in_array(mb_strtolower($name.':'.$language),$this->entries,true);
    }

    public function save(): bool
    {
        return function_exists('update_option')&&(bool)update_option(self::OPTION,$this->entries,false);
    }
}

final class TemplateCatalog
{
    public function __construct(private Store $store,private Config $config) {}
    public function sync(CloudApi $api): int
    {
        if($this->config->killSwitch()) throw new \DomainException('kill_switch'); $n=0;
        foreach($api->templates() as $t) {
            if(!isset($t['name'],$t['language'])) continue;
            $this->store->upsertTemplate(['name'=>mb_substr((string)$t['name'],0,128),'language'=>mb_substr((string)$t['language'],0,10),'category'=>mb_substr((string)($t['category']??''),0,20),'status'=>mb_substr((string)($t['status']??''),0,20),'purpose'=>$this->purpose((string)($t['category']??'')),'components'=>Store::json($t['components']??[]),'quality'=>mb_substr((string)($t['quality_score']['score']??''),0,20),'meta_id'=>mb_substr((string)($t['id']??''),0,40),'reason'=>mb_substr((string)($t['rejected_reason']??''),0,200),'synced_at'=>time()]); $n++;
        } return $n;
    }
    private function purpose(string $category): string { return strtoupper($category)==='MARKETING'?'marketing':(strtoupper($category)==='AUTHENTICATION'?'authentication':'utility'); }
}
