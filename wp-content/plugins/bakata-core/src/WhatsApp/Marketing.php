<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/**
 * What an advertising template needs before it can be sent, how the customer reads it and what Meta receives.
 * The values are typed once per campaign; {{primer_nombre}} and {{nombre}} change with each person.
 */
final class CampaignTemplate
{
    /** @var array<string,array<string,mixed>> */
    private array $parts=[];
    /** @var list<array<string,mixed>> */
    private array $buttons=[];

    public function __construct(?array $row)
    {
        foreach(Store::decode((string)($row['components']??'')) as $part)if(is_array($part))$this->parts[strtoupper((string)($part['type']??''))]=$part;
        $this->buttons=array_values(array_filter((array)($this->parts['BUTTONS']['buttons']??[]),'is_array'));
    }

    private function text(string $part): string { return (string)($this->parts[$part]['text']??''); }
    private function format(): string { return strtoupper((string)($this->parts['HEADER']['format']??'TEXT')); }
    private static function kind(array $button): string { return strtoupper((string)($button['type']??'')); }

    /** @return list<string> the names between braces: 1, 2… or words */
    private static function tokens(string $text): array
    { preg_match_all('/\{\{\s*([A-Za-z0-9_]+)\s*\}\}/',$text,$m);return array_values(array_unique($m[1])); }

    /** A value is named by the words around it: "Hasta el … tienes". */
    private static function around(string $text,string $token): string
    {
        $pieces=preg_split('/\{\{\s*([A-Za-z0-9_]+)\s*\}\}/',$text,-1,PREG_SPLIT_DELIM_CAPTURE);$at=1;while($pieces[$at]!==$token)$at+=2;
        $clean=static fn(string $piece):string=>(string)preg_replace('/[*~]|(?<!\w)_|_(?!\w)/u','',$piece);
        $lines=preg_split('/\R/u',$clean($pieces[$at-1]));$before=ltrim((string)preg_replace('/\A.*?((?:\S+\s*){0,3})\z/us','$1',end($lines)),' ,.;:');
        $after=preg_match('/\A(?:\s*\S+){1,2}/u',preg_split('/\R/u',$clean($pieces[$at+1]))[0],$m)===1?$m[0]:'';
        return trim($before.$after)===''?'Texto {{'.$token.'}}':trim($before.'…'.$after);
    }

    /** What this module cannot fill, in the words of the panel, or ''. */
    public function unsupported(): string
    {
        foreach(array_keys($this->parts) as $type)if(!in_array($type,['HEADER','BODY','FOOTER','BUTTONS'],true))return ['CAROUSEL'=>'un carrusel','LIMITED_TIME_OFFER'=>'una oferta con cuenta regresiva'][$type]??'una parte que el panel no conoce';
        if(!in_array($this->format(),['TEXT','IMAGE'],true))return ['VIDEO'=>'un video','GIF'=>'un video','DOCUMENT'=>'un documento','LOCATION'=>'una ubicación'][$this->format()]??'un encabezado que el panel no conoce';
        foreach($this->buttons as $button)if(!in_array(self::kind($button),['URL','QUICK_REPLY','PHONE_NUMBER','COPY_CODE'],true))return 'un botón que el panel no conoce';
        return '';
    }

    /** What has to be filled, in the order the customer reads it. @return list<array{key:string,label:string,kind:string,example:string}> */
    public function fields(): array
    {
        $out=[];$add=static function(string $key,string $label,string $kind,mixed $example) use(&$out):void{$out[]=['key'=>$key,'label'=>$label,'kind'=>$kind,'example'=>is_scalar($example)?(string)$example:''];};
        if($this->format()==='IMAGE')$add('header:image','Imagen','image','');
        foreach(self::tokens($this->text('HEADER')) as $i=>$token)$add('header:'.$token,'Título: '.self::around($this->text('HEADER'),$token),'text',$this->parts['HEADER']['example']['header_text'][$i]??'');
        foreach(self::tokens($this->text('BODY')) as $i=>$token)$add('body:'.$token,self::around($this->text('BODY'),$token),'text',$this->parts['BODY']['example']['body_text'][0][$i]??'');
        foreach($this->buttons as $i=>$button){
            if(self::kind($button)==='URL'&&self::tokens((string)($button['url']??''))!==[])$add('button:'.$i,'Final del enlace de «'.($button['text']??'').'»','link',$button['url']);
            if(self::kind($button)==='COPY_CODE')$add('button:'.$i,'Código de descuento','code',is_array($button['example']??null)?($button['example'][0]??''):($button['example']??''));
        }
        return $out;
    }

    /** One value for one person. Meta refuses line breaks and long runs of spaces. */
    public static function value(array $segment,string $key,?string $name): string
    {
        $name=trim((string)preg_replace('/\s+/u',' ',(string)$name));
        $text=preg_replace_callback('/\{\{\s*(primer_nombre|nombre)\s*\}\}/u',static fn(array $m):string=>$name===''?(string)($segment['no_name']??''):($m[1]==='nombre'?$name:explode(' ',$name)[0]),(string)($segment['params'][$key]??''));
        return trim((string)preg_replace('/\s+/u',' ',(string)$text));
    }

    /** @return array{title:string,image:string,body:string,footer:string,buttons:list<string>} what is not filled yet stays as {{1}} */
    public function read(array $segment,?string $name): array
    {
        $fill=static fn(string $part,string $text):string=>(string)preg_replace_callback('/\{\{\s*([A-Za-z0-9_]+)\s*\}\}/',static function(array $m) use($part,$segment,$name):string{$v=self::value($segment,$part.':'.$m[1],$name);return $v===''?$m[0]:$v;},$text);
        return ['title'=>$fill('header',$this->text('HEADER')),'image'=>$this->format()==='IMAGE'?self::value($segment,'header:image',null):'','body'=>$fill('body',$this->text('BODY')),'footer'=>$this->text('FOOTER'),
            'buttons'=>array_map(static fn(array $b):string=>self::kind($b)==='COPY_CODE'?'Copiar código':(string)($b['text']??''),$this->buttons)];
    }

    /** @return list<array<string,mixed>> the "components" of the message for one person */
    public function components(array $segment,?string $name): array
    {
        $texts=static fn(string $part,string $text):array=>array_map(static fn(string $token):array=>['type'=>'text']+(ctype_digit($token)?[]:['parameter_name'=>$token])+['text'=>mb_substr(self::value($segment,$part.':'.$token,$name),0,1024)],self::tokens($text));
        $out=[];
        if($this->format()==='IMAGE')$out[]=['type'=>'header','parameters'=>[['type'=>'image','image'=>['link'=>self::value($segment,'header:image',null)]]]];
        elseif(($title=$texts('header',$this->text('HEADER')))!==[])$out[]=['type'=>'header','parameters'=>$title];
        if(($body=$texts('body',$this->text('BODY')))!==[])$out[]=['type'=>'body','parameters'=>$body];
        foreach($this->fields() as $field)if(str_starts_with($field['key'],'button:')){
            $value=self::value($segment,$field['key'],$name);
            $out[]=['type'=>'button','sub_type'=>$field['kind']==='code'?'copy_code':'url','index'=>(int)substr($field['key'],7),
                'parameters'=>[$field['kind']==='code'?['type'=>'coupon_code','coupon_code'=>$value]:['type'=>'text','text'=>$value]]];
        }
        return $out;
    }

    /** Whether the message says how to stop receiving offers, in a way that works in this chat. */
    public function tellsHowToStop(): bool
    {
        foreach($this->buttons as $button)if(self::kind($button)==='QUICK_REPLY'&&Policy::asksToStop((string)($button['text']??'')))return true;
        return preg_match('/\b(baja|stop)\b/iu',$this->text('BODY').' '.$this->text('FOOTER'))===1;
    }
}

/** How many different people Meta lets the account write to in 24 hours, as read with the last template sync. */
final class AccountLimit
{
    public const OPTION='bakata_bcc_account_limit';

    /** Part that campaigns leave free every day for order notices. */
    private const RESERVE=0.1;

    /** What campaigns may use of it, as get(). */
    public static function forCampaigns(): ?int
    { $limit=self::get();return $limit===null||$limit===0?$limit:(int)floor($limit*(1-self::RESERVE)); }

    /** @return ?int null when it was never read, 0 when there is no limit */
    public static function get(): ?int
    { $value=function_exists('get_option')?get_option(self::OPTION,null):null;return is_numeric($value)?(int)$value:null; }

    /** "TIER_250", "TIER_2K"… or "TIER_UNLIMITED"; anything else keeps the last known one. */
    public static function save(string $tier): void
    { if(preg_match('/\ATIER_(?:(\d+)(K?)|UNLIMITED)\z/',$tier,$m)===1)update_option(self::OPTION,isset($m[1])?(int)$m[1]*($m[2]==='K'?1000:1):0,false); }
}

/**
 * Campaigns: drafts, who receives them, and how they leave.
 *
 * All messages share one queue in arrival order, so a campaign is never queued whole: the worker feeds it with the places
 * that answers to customers leave free, and only while it can really be sent. Each message then passes every gate of the
 * dispatcher (permission, opt-outs, legal hours, one advertising contact per day, amount, emergency switch).
 * `segment` keeps who receives it and what was typed for the template; `stats` keeps the place reached.
 */
final class Marketing
{
    private const SEGMENT_KEYS=['contact_ids','tags_any','tags_all','tags_none','has_wp_user','last_inbound_after','last_inbound_before','until','params','no_name'];
    private const CHUNK=500;
    public function __construct(private Store $store,private Policy $policy,private Config $config,private ?Clock $clock=null,private ?TemplateAllowlist $allowlist=null){}
    private function now():int{return $this->clock?->now()??time();}
    private function t(string $name):string{return $this->store->db->table($name);}
    private static function key(int $campaignId):string{return 'campaign:'.$campaignId.':contact:';}

    // ------------------------------------------------------------ Drafts

    /** A draft reaches nobody, so it can be prepared while campaigns are off. */
    public function createCampaign(string $name,string $template,string $language,array $segment,int $actor,?int $scheduledAt=null): int
    {
        if(preg_match('/\A[a-z0-9_]{1,128}\z/',$template)!==1)throw new \InvalidArgumentException('Invalid template.');
        return $this->store->db->insert('campaigns',['name'=>self::name($name),'template'=>$template,'language'=>mb_substr($language,0,10),'segment'=>Store::json($this->sanitizeSegment($segment)),'status'=>'draft','created_by'=>$actor,'scheduled_at'=>$scheduledAt,'created_at'=>$this->now(),'updated_at'=>$this->now()]);
    }
    private static function name(string $name): string
    { return mb_substr(trim((string)preg_replace('/\s+/u',' ',strip_tags($name))),0,120)?:'Campaña sin nombre'; }

    /** Only a draft changes: what was confirmed is sent as it was confirmed. */
    public function update(int $campaignId,string $name,array $segment,?int $scheduledAt): bool
    {
        return $this->store->db->transaction(function() use($campaignId,$name,$segment,$scheduledAt):bool{
            if(($this->locked($campaignId)['status']??'')!=='draft')return false;
            $this->store->db->update('campaigns',['name'=>self::name($name),'segment'=>Store::json($this->sanitizeSegment($segment)),'scheduled_at'=>$scheduledAt,'updated_at'=>$this->now()],['id'=>$campaignId,'status'=>'draft']);
            return ($this->find($campaignId)['status']??'')==='draft'; // not when somebody confirmed it meanwhile
        });
    }
    public function delete(int $campaignId): bool
    { return $this->store->db->exec('DELETE FROM '.$this->t('campaigns').' WHERE id=? AND status=?',[$campaignId,'draft'])===1; }

    private static function decode(array $row): array { return ['segment'=>Store::decode($row['segment']),'stats'=>Store::decode($row['stats'])]+$row; }
    public function find(int $campaignId): ?array
    { $row=$this->store->db->one('SELECT * FROM '.$this->t('campaigns').' WHERE id=?',[$campaignId]);return $row===null?null:self::decode($row); }
    /** @return list<array<string,mixed>> newest first */
    public function all(int $limit=50): array
    { return array_map(self::decode(...),$this->store->db->all('SELECT * FROM '.$this->t('campaigns').' ORDER BY id DESC LIMIT '.max(1,min(200,$limit)))); }
    public function template(array $campaign): ?array
    { return $this->store->db->one('SELECT * FROM '.$this->t('templates').' WHERE name=? AND language=?',[$campaign['template'],$campaign['language']]); }

    /** Names exactly what is on screen, the text of the message included, so that what is confirmed is what was read. */
    public static function revision(array $campaign,?array $template): string
    { return substr(hash('sha256',Store::json([$campaign['name'],$campaign['template'],$campaign['language'],$campaign['segment'],$campaign['scheduled_at']===null?null:(int)$campaign['scheduled_at'],self::message($template)])),0,16); }

    /**
     * From here the worker sends it when its time comes. Only once: a second click finds it is no longer a draft. Sent right
     * away it reaches at most the $people confirmed; a later one also reaches whoever accepts before its date, and says so.
     */
    public function approve(int $campaignId,int $actor,?string $revision=null,?int $people=null): bool
    {
        if(!$this->config->get('campaigns'))return false;
        return $this->store->db->transaction(function() use($campaignId,$actor,$revision,$people):bool{
            $c=$this->locked($campaignId);$template=$c===null?null:$this->template($c);if($c===null||$c['status']!=='draft'||($revision!==null&&!hash_equals(self::revision($c,$template),$revision)))return false;
            $this->store->db->update('campaigns',['status'=>'approved','stats'=>Store::json(['message'=>self::message($template)]+($people!==null&&(int)$c['scheduled_at']<=$this->now()?['most'=>$people]:[])+$c['stats']),'approved_by'=>$actor,'approved_at'=>$this->now(),'updated_at'=>$this->now()],['id'=>$campaignId]);
            $this->store->audit('operator:'.$actor,'campaign.approve','campaign',(string)$campaignId);return true;
        });
    }

    /**
     * What has not left does not leave. A message in the hands of the worker either finds the campaign stopped or is
     * already on its way: the answer waits for it (up to 20 s), so nothing leaves after saying that it stopped.
     */
    public function stop(int $campaignId,int $actor,?\Closure $wait=null): bool
    {
        $done=$this->store->db->transaction(function() use($campaignId,$actor):bool{
            if(!in_array($this->locked($campaignId)['status']??'',['approved','planned'],true))return false;
            $this->finish($campaignId,'stopped');$this->store->audit('operator:'.$actor,'campaign.stop','campaign',(string)$campaignId);return true;
        });
        for($i=0;$done&&$i<80&&$this->store->db->one('SELECT id FROM '.$this->t('outbox').' WHERE intent_key LIKE ? AND status=? LIMIT 1',[self::key($campaignId).'%','sending'])!==null;$i++)$wait!==null?$wait():usleep(250000);
        return $done;
    }
    private function finish(int $campaignId,string $status): void
    {
        $this->store->db->update('campaigns',['status'=>$status,'updated_at'=>$this->now()],['id'=>$campaignId]);
        $this->store->db->exec('UPDATE '.$this->t('outbox').' SET status=?,error=?,updated_at=? WHERE intent_key LIKE ? AND status IN (?,?)',['cancelled','campaign_'.$status,$this->now(),self::key($campaignId).'%','queued','retry']);
    }
    /** Asked for each message after taking it from the queue: 'closed' when its campaign ended, 'held' when Meta no longer lets it be used or its text is not the confirmed one, or ''. */
    public static function gate(Store $store,string $key): string
    {
        $c=preg_match('/\Acampaign:(\d+):contact:\d+\z/',$key,$m)===1?$store->db->one('SELECT * FROM '.$store->db->table('campaigns').' WHERE id=?',[(int)$m[1]]):null;
        if($c===null||!in_array($c['status'],['approved','planned'],true)||!self::inTime(Store::decode($c['segment']),$store->clock->now()))return 'closed';
        $template=$store->db->one('SELECT * FROM '.$store->db->table('templates').' WHERE name=? AND language=?',[$c['template'],$c['language']]);
        return self::confirmed(self::decode($c),$template)?'':'held';
    }
    /** Stopping and feeding take turns on the same row. */
    private function locked(int $campaignId): ?array
    { $row=$this->store->db->one('SELECT * FROM '.$this->t('campaigns').' WHERE id=?'.($this->store->db->driver()==='mysql'?' FOR UPDATE':''),[$campaignId]);return $row===null?null:self::decode($row); }

    // ------------------------------------------------------------ Who receives it

    /**
     * The next people the shop can write to, in order. `left_out` is '' for who receives it at $at, or why not: no_permission,
     * silenced (stopped everything), tags (not in the chosen group) or recent (another advertising message).
     * Four small queries by index instead of one join: with 10,000 people the join took 14 seconds in MariaDB.
     */
    private function people(array $segment,int $after,int $at): array
    {
        $rows=$this->store->db->all('SELECT * FROM '.$this->t('contacts').' WHERE id>? AND (phone_hash IS NOT NULL OR bsuid IS NOT NULL) ORDER BY id LIMIT '.self::CHUNK,[$after]);
        if($rows===[])return [];
        $range=[$after,(int)end($rows)['id']];$marks=static fn(array $v):string=>implode(',',array_fill(0,count($v),'?'));
        $answers=array_column($this->store->db->all('SELECT contact_id,granted FROM '.$this->t('consents').' WHERE contact_id>? AND contact_id<=? AND purpose=? ORDER BY id',[...$range,'marketing']),'granted','contact_id'); // the last one counts
        $subjects=array_values(array_filter([...array_column($rows,'phone_hash'),...array_column($rows,'bsuid')]));
        $silenced=array_flip(array_column($this->store->db->all('SELECT subject FROM '.$this->t('suppression').' WHERE scope IN (?,?) AND subject IN ('.$marks($subjects).')',['marketing','all',...$subjects]),'subject'));
        $recent=array_flip(array_column($this->store->db->all('SELECT DISTINCT contact_id FROM '.$this->t('outbox').' WHERE contact_id>? AND contact_id<=? AND purpose=? AND created_at>=? AND status NOT IN (?,?,?)',
            [...$range,'marketing',$at-(int)$this->config->get('marketing_per_contact_days')*86400,'blocked','cancelled','failed']),'contact_id'));
        foreach($rows as &$row)$row['left_out']=match(true){(int)($answers[$row['id']]??0)!==1=>'no_permission',isset($silenced[$row['phone_hash']??''])||isset($silenced[$row['bsuid']??''])=>'silenced',
            !$this->matches($row,$segment)=>'tags',isset($recent[$row['id']])=>'recent',default=>''};
        return $rows;
    }

    /** How many would receive it at that moment, and how many of the known people would not, and why; $from tells the place reached. @return array{in:int,no_permission:int,tags:int,recent:int,silenced:int} */
    public function audience(array $segment,?int $at=null,int $from=0): array
    {
        $at=max($this->now(),(int)$at);$segment=$this->sanitizeSegment($segment);$out=['in'=>0,'no_permission'=>0,'tags'=>0,'recent'=>0,'silenced'=>0];
        for($after=$from;($people=$this->people($segment,$after,$at))!==[];$after=(int)end($people)['id'])foreach($people as $person)$out[$person['left_out']?:'in']++;
        return $out;
    }

    /** Last answer of everybody the shop can write to. @return array{yes:int,no:int,unknown:int,sources:array<string,int>} */
    public function permissions(): array
    {
        $consents=$this->t('consents');$out=['yes'=>0,'no'=>0,'unknown'=>0,'sources'=>[]];$reachable='(k.phone_hash IS NOT NULL OR k.bsuid IS NOT NULL)';
        foreach($this->store->db->all('SELECT c.granted,c.source,COUNT(*) n FROM '.$consents.' c JOIN '.$this->t('contacts').' k ON k.id=c.contact_id WHERE c.purpose=? AND '.$reachable.' AND NOT EXISTS (SELECT 1 FROM '.$consents.' n WHERE n.contact_id=c.contact_id AND n.purpose=c.purpose AND n.id>c.id) GROUP BY c.granted,c.source ORDER BY n DESC',['marketing']) as $row){
            $out[(int)$row['granted']===1?'yes':'no']+=(int)$row['n'];if((int)$row['granted']===1)$out['sources'][(string)$row['source']]=(int)$row['n'];
        }
        $out['unknown']=max(0,(int)$this->store->db->one('SELECT COUNT(*) n FROM '.$this->t('contacts').' k WHERE '.$reachable)['n']-$out['yes']-$out['no']);
        return $out;
    }

    /** Deterministic list for an approved and due campaign. */
    public function plan(int $campaignId,int $limit=10000): array
    {
        $c=$this->config->get('campaigns')?$this->find($campaignId):null;if($c===null||!$this->due($c)||!$this->sendable($c))return [];
        $out=[];for($after=0;($people=$this->people($c['segment'],$after,$this->now()))!==[];$after=(int)end($people)['id'])foreach($people as $person)if($person['left_out']===''&&count($out)<$limit)$out[]=['contact_id'=>(int)$person['id'],'template'=>$c['template'],'language'=>$c['language']];
        return $out;
    }
    private function due(array $c): bool { return $c['status']==='approved'&&($c['scheduled_at']===null||(int)$c['scheduled_at']<=$this->now())&&self::inTime($c['segment'],$this->now()); }
    /** The last minute before its deadline is not used, so that none leaves late. */
    private static function inTime(array $segment,int $now): bool { $until=(int)($segment['until']??0);return $until===0||$until>=$now+60; }
    /** Approved by Meta, and still with the text that the operator read when confirming. */
    private function sendable(array $c): bool
    { return self::confirmed($c,$this->template($c)); }
    private static function confirmed(array $c,?array $t): bool
    { return $t!==null&&$t['status']==='APPROVED'&&$t['purpose']==='marketing'&&Store::json($c['stats']['message']??self::message($t))===Store::json(self::message($t)); }
    /** The parts of a message, without the examples: Meta gives another link to the example picture in every sync. */
    private static function message(?array $template): array
    {
        $text=static function(mixed $part) use(&$text):mixed{if(!is_array($part))return $part;unset($part['example']);return array_map($text,$part);};
        return $text(Store::decode($template['components']??null));
    }

    // ------------------------------------------------------------ How it leaves

    /** Why no campaign can leave right now, or why this one cannot; '' when it can. The worker obeys it and the panel tells it. */
    public function hold(?array $campaign=null): string
    {
        if($campaign!==null&&(!$this->sendable($campaign)||($this->allowlist!==null&&!$this->allowlist->allowed($campaign['template'],$campaign['language']))))return 'template';
        if($this->config->killSwitch()||!$this->config->liveSendAllowed())return 'sending_off';
        if(!$this->config->campaignsAllowed())return 'campaigns_off';
        if(!$this->policy->withinAttentionWindow())return 'hours';
        $waiting=(int)$this->store->db->one('SELECT COUNT(*) n FROM '.$this->t('outbox').' WHERE purpose=? AND status IN (?,?,?)',['marketing','queued','retry','sending'])['n'];
        if((new BudgetGuard($this->store,$this->config))->room((int)$this->config->get('price_marketing_minor'))<=$waiting)return 'budget';
        return $this->accountRoom()<=0?'account_limit':'';
    }

    /**
     * People Meta still lets the account write to in these 24 hours, counted by when each message left. Those still waiting
     * keep their place: an order notice goes before a promotion. Without the limit of the account nobody is held back.
     */
    private function accountRoom(): int
    {
        $limit=AccountLimit::forCampaigns();if($limit===null||$limit===0)return PHP_INT_MAX;
        $reached=(int)$this->store->db->one('SELECT COUNT(DISTINCT contact_id) n FROM '.$this->t('outbox').' WHERE kind=? AND ((status IN (?,?,?,?,?) AND next_attempt_at>?) OR status IN (?,?,?))',
            ['template','sent','delivered','read','played','ambiguous',$this->now()-86400,'queued','retry','sending'])['n'];
        return $limit-$reached;
    }

    /** Called before each round of sending. Only takes the places that the messages already waiting leave free. @return int messages queued */
    public function feed(int $places): int
    {
        $this->expire();if($this->hold()!=='')return 0;
        $waiting=(int)$this->store->db->one('SELECT COUNT(*) n FROM '.$this->t('outbox').' WHERE status IN (?,?) AND (next_attempt_at<=? OR source=?)',['queued','retry',$this->now(),'campaign'])['n'];
        $places=min($places-$waiting,$this->accountRoom(),(new BudgetGuard($this->store,$this->config))->room((int)$this->config->get('price_marketing_minor'))-$waiting);$fed=0;
        foreach($this->store->db->all('SELECT id FROM '.$this->t('campaigns').' WHERE status=? AND (scheduled_at IS NULL OR scheduled_at<=?) ORDER BY id',['approved',$this->now()]) as $row)if($places>$fed)$fed+=$this->expand((int)$row['id'],$places-$fed)['created'];
        return $fed;
    }
    /** After its last day a promotion is no longer true: what has not left does not leave. */
    private function expire(): void
    {
        $open=array_column($this->store->db->all('SELECT id FROM '.$this->t('campaigns').' WHERE status=?',['approved']),'id');
        foreach($this->store->db->all('SELECT intent_key FROM '.$this->t('outbox').' WHERE source=? AND status IN (?,?)',['campaign','queued','retry']) as $row)$open[]=explode(':',(string)$row['intent_key'])[1]??0;
        foreach(array_unique(array_map('intval',$open)) as $id)$this->store->db->transaction(function() use($id):void{
            $c=$this->locked($id);$until=(int)($c['segment']['until']??0);
            if($until>0&&$until<$this->now()&&in_array($c['status'],['approved','planned'],true))$this->finish($id,'expired');
        });
    }

    /**
     * Queues up to $places people of an approved and due campaign. No network call occurs here. The messages and the place
     * reached are saved together, and the key is unique per person: a restart goes on without repeating anybody.
     */
    public function expand(int $campaignId,int $places=10000): array
    {
        $none=['planned'=>0,'created'=>0];
        if(!$this->config->get('campaigns'))return $none+['blocked'=>'campaigns_disabled'];
        return $this->store->db->transaction(function() use($campaignId,$places,$none):array{
            $c=$this->locked($campaignId);if($c===null||!$this->due($c))return $none;
            if(!$this->sendable($c))return $none+['blocked'=>'template_not_approved'];
            if($this->allowlist!==null&&!$this->allowlist->allowed($c['template'],$c['language']))return $none+['blocked'=>'template_not_allowed'];
            if(!$this->policy->withinAttentionWindow())return $none+['blocked'=>'hours'];
            $template=new CampaignTemplate($this->template($c));$planned=0;$created=0;$after=(int)($c['stats']['reached']??0);
            $queued=(int)($c['stats']['queued']??0);$most=(int)($c['stats']['most']??PHP_INT_MAX);$places=min($places,$most-$queued);
            while($planned<$places&&($people=$this->people($c['segment'],$after,$this->now()))!==[])foreach($people as $person){
                if($planned>=$places)break;
                $after=(int)$person['id'];if($person['left_out']!=='')continue;
                $planned++;$components=$template->components($c['segment'],$person['name']);$read=$template->read($c['segment'],$person['name']);
                $payload=['_read'=>trim($read['title']."\n".$read['body']),'messaging_product'=>'whatsapp','recipient_type'=>'individual','type'=>'template','template'=>['name'=>$c['template'],'language'=>['code'=>$c['language']]]+($components===[]?[]:['components'=>$components])];
                if($this->store->enqueue(self::key($campaignId).$after,$after,'marketing','template',$payload,'campaign')['created'])$created++;
            }
            $this->store->db->update('campaigns',['status'=>$queued+$created>=$most||$this->people($c['segment'],$after,$this->now())===[]?'planned':'approved','stats'=>Store::json(['reached'=>$after,'queued'=>$queued+$created]+$c['stats']),'updated_at'=>$this->now()],['id'=>$campaignId]);
            return ['planned'=>$planned,'created'=>$created];
        });
    }

    /** `answered` are the people who wrote afterwards. @return array{waiting:int,sent:int,delivered:int,read:int,unknown:int,cancelled:int,answered:int,problems:array<string,int>} */
    public function results(int $campaignId): array
    {
        $kept=$this->find($campaignId)['stats']['kept']??['until'=>0,'results'=>[]];$out=$this->tally($campaignId,(int)$kept['until'],PHP_INT_MAX);
        return self::add($out,$kept['results']);
    }
    private static function add(array $a,array $b): array
    {
        foreach($b as $key=>$n)if($key!=='problems')$a[$key]+=$n;else foreach($n as $why=>$m)$a['problems'][$why]=($a['problems'][$why]??0)+$m;
        arsort($a['problems']);return $a;
    }

    /** Before the automatic clean-up deletes the messages older than $before, their figures stay with the campaign. Repeating it adds nothing. */
    public function keep(int $before): void
    {
        foreach($this->store->db->all('SELECT id FROM '.$this->t('campaigns').' WHERE status<>? AND approved_at<?',['draft',$before]) as $row)$this->store->db->transaction(function() use($row,$before):void{
            $c=$this->locked((int)$row['id']);$kept=$c['stats']['kept']??['until'=>0,'results'=>[]];
            $old=$this->tally((int)$c['id'],(int)$kept['until'],$before);if(array_sum(array_diff_key($old,['problems'=>1]))+array_sum($old['problems'])===0)return;
            $this->store->db->update('campaigns',['stats'=>Store::json(['kept'=>['until'=>$before,'results'=>self::add($old,$kept['results'])]]+$c['stats'])],['id'=>(int)$c['id']]);
        });
    }

    /** Figures of the messages created from $from until just before $to. */
    private function tally(int $campaignId,int $from,int $to): array
    {
        $out=['waiting'=>0,'sent'=>0,'delivered'=>0,'read'=>0,'unknown'=>0,'cancelled'=>0,'answered'=>0,'problems'=>[]];
        foreach($this->store->db->all('SELECT status,error,error_code,COUNT(*) n,COUNT(conversation_id) answered FROM '.$this->t('outbox').' WHERE intent_key LIKE ? AND created_at>=? AND created_at<? GROUP BY status,error,error_code',[self::key($campaignId).'%',$from,$to]) as $row){
            $bucket=['queued'=>'waiting','retry'=>'waiting','sending'=>'waiting','ambiguous'=>'unknown','played'=>'read'][$row['status']]??$row['status'];$n=(int)$row['n'];$out['answered']+=(int)$row['answered'];
            if(isset($out[$bucket]))$out[$bucket]+=$n;
            else{$why=(int)$row['error_code']>0?(string)(int)$row['error_code']:(string)$row['error'];$out['problems'][$why]=($out['problems'][$why]??0)+$n;}
        }
        return $out;
    }

    /** When somebody answers, the chat shows what they received: whoever attends them, person or AI, needs to know. @return array<int,string> added messages: id => wamid */
    public function showInChat(array $conversation): array
    {
        $added=[];
        foreach($this->store->db->all('SELECT id,intent_key,payload,wamid,status,created_at FROM '.$this->t('outbox').' WHERE contact_id=? AND purpose=? AND source=? AND conversation_id IS NULL AND created_at>? AND status IN (?,?,?) ORDER BY id DESC LIMIT 3',
            [(int)$conversation['contact_id'],'marketing','campaign',$this->now()-30*86400,'sent','delivered','read']) as $row){
            $c=$this->find((int)explode(':',(string)$row['intent_key'])[1]);if($c===null)continue;
            // Deleted in the app before it was shown here: it appears as deleted, without its words.
            $person=$this->store->contactById((int)$conversation['contact_id']);
            $revoked=$this->store->wasRevoked([$person['bsuid']??null,$person['phone_hash']??null],(string)$row['wamid']);
            $body=$revoked?null:((string)(Store::decode((string)$row['payload'])['_read']??'')?:'Campaña «'.$c['name'].'»');
            $message=$this->store->addMessage($conversation,'out',$revoked?'revoked':'template',$body,'campaign',(string)$row['wamid'],null,(int)$row['id'],(string)$row['status']);
            if($revoked&&$message>0)$this->store->revokeMessage(['id'=>$message,'conversation_id'=>$conversation['id']]);
            $this->store->db->update('messages',['created_at'=>(int)$row['created_at']],['id'=>$message]);
            $this->store->db->update('outbox',['conversation_id'=>(int)$conversation['id']],['id'=>(int)$row['id']]);
            if($message>0)$added[$message]=(string)$row['wamid'];
        }
        return $added;
    }

    private function sanitizeSegment(array $segment):array
    {
        $clean=[];$list=static fn(mixed $v):array=>is_array($v)?$v:[];
        foreach(self::SEGMENT_KEYS as $key){
            if(!array_key_exists($key,$segment))continue;$value=$segment[$key];
            $clean[$key]=match($key){
                'contact_ids'=>array_values(array_unique(array_filter(array_map('intval',$list($value)),static fn(int $v):bool=>$v>0))),
                'tags_any','tags_all','tags_none'=>array_values(array_unique(array_merge(...array_map(static fn(mixed $v):array=>Tags::normalize((string)$v),array_values($list($value)))))),
                'has_wp_user'=>(bool)$value,'no_name'=>mb_substr(trim(strip_tags((string)$value)),0,40),
                'params'=>array_map(static fn(mixed $v):string=>mb_substr(trim(strip_tags((string)$v)),0,1000),array_filter($list($value),static fn(mixed $v,mixed $k):bool=>is_scalar($v)&&preg_match('/\A(?:header|body|button):[A-Za-z0-9_]{1,60}\z/',(string)$k)===1,ARRAY_FILTER_USE_BOTH)),
                default=>max(0,(int)$value)};
        }
        return $clean;
    }
    private function matches(array $contact,array $segment):bool
    {
        $tags=Tags::normalize((string)($contact['tags']??''));$last=(int)($contact['last_inbound_at']??0);
        return !(isset($segment['contact_ids'])&&!in_array((int)$contact['id'],$segment['contact_ids'],true))
            &&!(($segment['tags_any']??[])!==[]&&array_intersect($segment['tags_any'],$tags)===[])&&array_diff($segment['tags_all']??[],$tags)===[]&&array_intersect($segment['tags_none']??[],$tags)===[]
            &&!(isset($segment['has_wp_user'])&&((int)($contact['wp_user_id']??0)>0)!==$segment['has_wp_user'])
            &&!(isset($segment['last_inbound_after'])&&$last<$segment['last_inbound_after'])&&!(isset($segment['last_inbound_before'])&&($last===0||$last>$segment['last_inbound_before']));
    }
}

final class LifecycleMarketing
{
    public function __construct(private Store $store,private Policy $policy,private Config $config,private ?Clock $clock=null){}
    private function eligibleContact(int $contactId):?array{$contact=$this->store->contactById($contactId);return $contact&&$this->policy->hasConsent($contactId,'marketing')&&!$this->policy->isSuppressed($contact,'marketing')?$contact:null;}
    public function crossSell(int $orderId,int $contactId,array $purchasedSkus,array $recommendations):array
    {if(!$this->config->get('campaigns')||!$this->eligibleContact($contactId))return [];$items=[];foreach($recommendations as $item){$sku=mb_substr((string)($item['sku']??''),0,80);if($sku!==''&&!in_array($sku,$purchasedSkus,true)&&($item['in_stock']??false)===true)$items[]=['sku'=>$sku,'name'=>mb_substr((string)($item['name']??''),0,120)];if(count($items)===3)break;}return $items===[]?[]:['kind'=>'cross_sell','order_id'=>$orderId,'contact_id'=>$contactId,'items'=>$items];}
    public function loyalty(int $contactId,int $completedOrders,int $revenueMinor):array
    {if(!$this->config->get('campaigns')||!$this->eligibleContact($contactId)||$completedOrders<2)return [];return ['kind'=>'loyalty','contact_id'=>$contactId,'tier'=>$completedOrders>=5||$revenueMinor>=100000000?'gold':'returning','completed_orders'=>$completedOrders];}
    public function review(int $orderId,int $contactId,int $deliveredAt,bool $alreadyReviewed=false):array
    {$now=$this->clock?->now()??time();if(!$this->config->get('campaigns')||!$this->eligibleContact($contactId)||$alreadyReviewed||$deliveredAt>$now-2*86400||$deliveredAt<$now-30*86400)return [];return ['kind'=>'review','order_id'=>$orderId,'contact_id'=>$contactId,'delivered_at'=>$deliveredAt];}
}
