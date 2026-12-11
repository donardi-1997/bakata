<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/** Consent-gated marketing planning. Expansion requires campaign flag and approval; delivery still requires Dispatcher gates. */
final class Marketing
{
    private const SEGMENT_KEYS=['contact_ids','tags_any','tags_all','has_wp_user','last_inbound_after','last_inbound_before'];
    public function __construct(private Store $store,private Policy $policy,private Config $config,private ?Clock $clock=null,private ?TemplateAllowlist $allowlist=null){}
    private function now():int{return $this->clock?->now()??time();}
    public function createCampaign(string $name,string $template,string $language,array $segment,int $actor,?int $scheduledAt=null): int
    {
        if(!$this->config->get('campaigns'))throw new \LogicException('Campaigns are disabled.');$segment=$this->sanitizeSegment($segment);if(preg_match('/\A[a-z0-9_]{1,128}\z/',$template)!==1)throw new \InvalidArgumentException('Invalid template.');
        return $this->store->db->insert('campaigns',['name'=>mb_substr(trim(strip_tags($name)),0,120),'template'=>$template,'language'=>mb_substr($language,0,10),'segment'=>Store::json($segment),'status'=>'draft','created_by'=>$actor,'scheduled_at'=>$scheduledAt,'created_at'=>$this->now(),'updated_at'=>$this->now()]);
    }
    public function approve(int $campaignId,int $actor): bool
    {if(!$this->config->get('campaigns'))return false;return $this->store->db->update('campaigns',['status'=>'approved','approved_by'=>$actor,'approved_at'=>$this->now(),'updated_at'=>$this->now()],['id'=>$campaignId])===1;}
    public function schedule(int $campaignId,int $scheduledAt): bool
    {if(!$this->config->get('campaigns')||$scheduledAt<$this->now())return false;return $this->store->db->update('campaigns',['scheduled_at'=>$scheduledAt,'updated_at'=>$this->now()],['id'=>$campaignId])===1;}
    /** Deterministic segment expansion; contacts are ordered by id and every filter is allowlisted. */
    public function plan(int $campaignId,int $limit=10000): array
    {
        if(!$this->config->get('campaigns'))return [];$c=$this->store->db->one('SELECT * FROM '.$this->store->db->table('campaigns').' WHERE id=? AND status=?',[$campaignId,'approved']);if(!$c||($c['scheduled_at']!==null&&(int)$c['scheduled_at']>$this->now()))return [];
        $template=$this->store->db->one('SELECT id FROM '.$this->store->db->table('templates').' WHERE name=? AND language=? AND status=? AND purpose=?',[$c['template'],$c['language'],'APPROVED','marketing']);if(!$template)return [];
        $segment=$this->sanitizeSegment(Store::decode($c['segment']));$rows=$this->store->db->all('SELECT * FROM '.$this->store->db->table('contacts').' ORDER BY id LIMIT '.max(1,min(10000,$limit)));$out=[];
        foreach($rows as $contact){if(!$this->matches($contact,$segment)||!$this->policy->hasConsent((int)$contact['id'],'marketing')||$this->policy->isSuppressed($contact,'marketing'))continue;[$allowed]=$this->policy->canSend($contact,'marketing');if(!$allowed)continue;$out[]=['contact_id'=>(int)$contact['id'],'template'=>$c['template'],'language'=>$c['language']];}
        return $out;
    }
    /** Persist due plans as idempotent outbox intents. No network call occurs here. */
    public function expand(int $campaignId): array
    {
        if(!$this->config->get('campaigns'))return ['created'=>0,'blocked'=>'campaigns_disabled'];
        $plan=$this->plan($campaignId);
        if($this->allowlist!==null&&$plan!==[]&&!$this->allowlist->allowed($plan[0]['template'],$plan[0]['language']))return ['planned'=>0,'created'=>0,'blocked'=>'template_not_allowed'];
        $created=0;$planned=0;foreach($plan as $row){$planned++;$key='campaign:'.$campaignId.':contact:'.$row['contact_id'];$payload=['messaging_product'=>'whatsapp','recipient_type'=>'individual','type'=>'template','template'=>['name'=>$row['template'],'language'=>['code'=>$row['language']]],'biz_opaque_callback_data'=>$key];$intent=$this->store->enqueue($key,$row['contact_id'],'marketing','template',$payload,'campaign');if($intent['created'])$created++;}
        if($planned>0)$this->store->db->update('campaigns',['status'=>'planned','stats'=>Store::json(['planned'=>$planned,'created'=>$created]),'updated_at'=>$this->now()],['id'=>$campaignId]);return ['planned'=>$planned,'created'=>$created];
    }
    private function sanitizeSegment(array $segment):array
    {
        $clean=[];foreach(self::SEGMENT_KEYS as $key){if(!array_key_exists($key,$segment))continue;$value=$segment[$key];if(in_array($key,['contact_ids'],true))$clean[$key]=array_values(array_unique(array_filter(array_map('intval',is_array($value)?$value:[]),static fn($v)=>$v>0)));elseif(in_array($key,['tags_any','tags_all'],true))$clean[$key]=array_values(array_unique(array_filter(array_map(static fn($v)=>mb_substr(preg_replace('/[^a-z0-9_-]/','',strtolower((string)$v))??'',0,40),is_array($value)?$value:[]))));elseif($key==='has_wp_user')$clean[$key]=(bool)$value;else $clean[$key]=max(0,(int)$value);}
        return $clean;
    }
    private function matches(array $contact,array $segment):bool
    {
        $id=(int)$contact['id'];if(isset($segment['contact_ids'])&&!in_array($id,$segment['contact_ids'],true))return false;$tags=array_values(array_filter(array_map('trim',explode(',',(string)($contact['tags']??'')))));if(($segment['tags_any']??[])&&!array_intersect($segment['tags_any'],$tags))return false;if(($segment['tags_all']??[])&&array_diff($segment['tags_all'],$tags))return false;if(isset($segment['has_wp_user'])&&((int)($contact['wp_user_id']??0)>0)!==$segment['has_wp_user'])return false;$last=(int)($contact['last_inbound_at']??0);if(isset($segment['last_inbound_after'])&&$last<(int)$segment['last_inbound_after'])return false;if(isset($segment['last_inbound_before'])&&($last===0||$last>(int)$segment['last_inbound_before']))return false;return true;
    }
}

/** Cross-sell, loyalty and review eligibility from authorized order facts; output is a plan, never an automatic send. */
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
