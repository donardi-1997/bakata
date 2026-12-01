<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/** Consent-gated marketing primitives; no campaign can send without explicit approval. */
final class Marketing
{
    public function __construct(private Store $store,private Policy $policy,private Config $config){}
    public function createCampaign(string $name,string $template,string $language,array $segment,int $actor): int
    {
        if(!$this->config->get('campaigns')) throw new \LogicException('Campaigns are disabled.');
        return $this->store->db->insert('campaigns',['name'=>mb_substr($name,0,120),'template'=>mb_substr($template,0,128),'language'=>mb_substr($language,0,10),'segment'=>Store::json($segment),'status'=>'draft','created_by'=>$actor,'created_at'=>time(),'updated_at'=>time()]);
    }
    public function approve(int $campaignId,int $actor): bool
    { if(!$this->config->get('campaigns'))return false;return $this->store->db->update('campaigns',['status'=>'approved','approved_by'=>$actor,'approved_at'=>time(),'updated_at'=>time()],['id'=>$campaignId])===1; }
    /** Expands only contacts with current consent and no suppression; actual delivery remains outbox-gated. */
    public function plan(int $campaignId): array
    {
        $c=$this->store->db->one('SELECT * FROM '.$this->store->db->table('campaigns').' WHERE id=? AND status=?',[$campaignId,'approved']);if(!$c)return [];
        $segment=Store::decode($c['segment']);$rows=$this->store->db->all('SELECT * FROM '.$this->store->db->table('contacts').' ORDER BY id LIMIT 10000');$out=[];
        foreach($rows as $contact){if($this->policy->hasConsent((int)$contact['id'],'marketing')&&!$this->policy->isSuppressed($contact,'marketing'))$out[]=['contact_id'=>(int)$contact['id'],'template'=>$c['template'],'language'=>$c['language']];}
        return $out;
    }
}
