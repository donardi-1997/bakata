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
interface MediaInterpreter{public function transcribe(string $bytes,string $mime):?string;public function describe(string $bytes,string $mime):?string;}
final class DisabledMediaInterpreter implements MediaInterpreter{public function transcribe(string $bytes,string $mime):?string{return null;}public function describe(string $bytes,string $mime):?string{return null;}}
final class Automations
{
    public function __construct(private Store $store,private Policy $policy,private Config $config,private ?Clock $clock=null){}
    public function upsertCart(string $key,?int $contactId,?int $userId,int $total,array $items):int
    {if(preg_match('/\A[a-f0-9]{8,64}\z/',$key)!==1||$total<0)throw new \InvalidArgumentException('Invalid cart.');$now=$this->clock?->now()??time();$r=$this->store->db->one('SELECT id FROM '.$this->store->db->table('carts').' WHERE cart_key=?',[$key]);$row=['cart_key'=>$key,'contact_id'=>$contactId,'wp_user_id'=>$userId,'total_minor'=>$total,'items'=>Store::json($items),'status'=>'active','updated_at'=>$now];if($r){$this->store->db->update('carts',$row,['id'=>(int)$r['id']]);return (int)$r['id'];}$row['created_at']=$now;return $this->store->db->insert('carts',$row);}
    public function recoveryPlan(int $limit=100):array
    {$now=$this->clock?->now()??time();$rows=$this->store->db->all('SELECT * FROM '.$this->store->db->table('carts').' WHERE status=? AND updated_at<? AND reminded_at IS NULL AND contact_id IS NOT NULL ORDER BY updated_at LIMIT '.max(1,min(500,$limit)),['active',$now-86400]);$out=[];foreach($rows as $r){$c=$this->store->contactById((int)$r['contact_id']);if($c&&$this->policy->hasConsent((int)$c['id'],'marketing')&&!$this->policy->isSuppressed($c,'marketing'))$out[]=['cart_id'=>(int)$r['id'],'contact_id'=>(int)$r['contact_id'],'total_minor'=>(int)$r['total_minor'],'items'=>Store::decode($r['items'])];}return $out;}
    public function markPlanned(int $id):void{$now=$this->clock?->now()??time();$this->store->db->update('carts',['status'=>'reminder_planned','reminded_at'=>$now,'updated_at'=>$now],['id'=>$id]);}
}
