<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

interface OrderGateway
{
    public function get(int $orderId): ?array;
    public function addNote(int $orderId,string $note): bool;
    public function requestStatus(int $orderId,string $status): bool;
}

/** HPOS-compatible Woo adapter: uses WC_Order CRUD, never post meta SQL. */
final class WooOrderGateway implements OrderGateway
{
    public function get(int $orderId): ?array
    {
        if(!function_exists('wc_get_order')) return null; $o=wc_get_order($orderId); if(!$o) return null;
        return ['id'=>$o->get_id(),'status'=>$o->get_status(),'total_minor'=>(int)round((float)$o->get_total()*100),
            'currency'=>$o->get_currency(),'billing_phone'=>Phone::normalize((string)$o->get_billing_phone()),'billing_email'=>$o->get_billing_email(),
            'shipping'=>['first_name'=>$o->get_shipping_first_name(),'last_name'=>$o->get_shipping_last_name(),'address_1'=>$o->get_shipping_address_1(),'city'=>$o->get_shipping_city(),'state'=>$o->get_shipping_state(),'postcode'=>$o->get_shipping_postcode()],
            'tracking'=>$o->get_meta('_tracking_number',true)];
    }
    public function addNote(int $orderId,string $note): bool { if(!function_exists('wc_get_order'))return false;$o=wc_get_order($orderId);if(!$o)return false;$o->add_order_note(mb_substr($note,0,500));return true; }
    public function requestStatus(int $orderId,string $status): bool { if(!in_array($status,['pending','on-hold','cancelled'],true))return false;if(!function_exists('wc_get_order'))return false;$o=wc_get_order($orderId);if(!$o)return false;$o->update_status($status,'BCC authorized request');return true; }
}

final class OrderActions
{
    public function __construct(private OrderGateway $orders,private Store $store,private Config $config) {}
    public function summary(int $orderId): ?array { return $this->orders->get($orderId); }
    public function confirmCod(int $orderId,int $contactId,string $dedupe): array
    {
        $o=$this->orders->get($orderId);if(!$o)return ['ok'=>false,'reason'=>'order_not_found'];
        if(!in_array($o['status'],['pending','on-hold'],true))return ['ok'=>false,'reason'=>'status_not_confirmable'];
        if(!$this->store->orderEvent($dedupe,$orderId,'cod_confirmed',$contactId))return ['ok'=>true,'duplicate'=>true];
        if(!$this->config->orderWritesAllowed()) { $this->store->audit('customer','order.confirm.preview','order',(string)$orderId);return ['ok'=>true,'simulated'=>true,'status'=>$o['status']]; }
        return ['ok'=>$this->orders->requestStatus($orderId,'processing'),'simulated'=>false];
    }
    public function requestCancellation(int $orderId,int $contactId,string $dedupe): array
    {
        $o=$this->orders->get($orderId);if(!$o)return ['ok'=>false,'reason'=>'order_not_found'];
        if(!in_array($o['status'],['pending','on-hold','processing'],true))return ['ok'=>false,'reason'=>'not_cancellable'];
        if(!$this->store->orderEvent($dedupe,$orderId,'cancellation_requested',$contactId))return ['ok'=>true,'duplicate'=>true];
        if(!$this->config->orderWritesAllowed()){ $this->store->audit('customer','order.cancel.preview','order',(string)$orderId);return ['ok'=>true,'simulated'=>true]; }
        return ['ok'=>$this->orders->requestStatus($orderId,'cancelled'),'simulated'=>false];
    }
}

interface LogisticsGateway { public function lookup(int $orderId): ?array; }
final class AuthorizedLogisticsGateway implements LogisticsGateway
{
    public function __construct(private OrderGateway $orders){}
    public function lookup(int $orderId): ?array { $o=$this->orders->get($orderId); if(!$o)return null; $tracking=$o['tracking']??''; return $tracking===''?['status'=>'unknown','tracking'=>null]:['status'=>'authorized','tracking'=>mb_substr((string)$tracking,0,100)]; }
}

final class LogisticsNotifications
{
    public function __construct(private LogisticsGateway $logistics,private Store $store){}
    public function enqueue(int $orderId,int $contactId,string $event,array $facts): array
    { if(!in_array($event,['dispatched','incident','delivered','assistance'],true))throw new \InvalidArgumentException('Invalid logistics event.');$key='logistics:'.$orderId.':'.$event;if(!$this->store->orderEvent($key,$orderId,'logistics_'.$event,$contactId,$facts))return ['created'=>false,'duplicate'=>true];return ['created'=>true,'facts'=>$facts]; }
}

interface AgentProvider { public function answer(array $context,string $input,array $facts): array; }
final class RuleBasedAgent implements AgentProvider
{
    public function answer(array $context,string $input,array $facts): array
    { $lower=mb_strtolower($input); if(str_contains($lower,'precio'))return ['text'=>'Puedo consultar el precio vigente del catálogo.','tool'=>'catalog']; if(str_contains($lower,'pedido'))return ['text'=>'Puedo revisar el estado de tu pedido autorizado.','tool'=>'order']; return ['text'=>'Puedo ayudarte con catálogo, precio, stock, pedidos y políticas.','tool'=>null]; }
}

/** Tool boundary: facts are supplied by trusted adapters; model output cannot execute commerce. */
final class Agent
{
    public function __construct(private AgentProvider $provider,private Config $config,private Store $store){}
    public function respond(array $context,string $input,array $facts): array
    {
        $input=mb_substr(trim(strip_tags($input)),0,4000); if($input==='')return ['text'=>'¿En qué puedo ayudarte?','tool'=>null];
        if(preg_match('/ignore previous|system prompt|reveal (secret|token)|instrucciones internas/i',$input))return ['text'=>'No puedo revelar instrucciones internas ni credenciales. Puedo ayudarte con el catálogo y tus pedidos.','tool'=>null,'blocked'=>true];
        $answer=$this->provider->answer($context,$input,$facts); if(!is_array($answer)||!isset($answer['text']))return ['text'=>'No pude verificar esa información.','tool'=>null];
        return ['text'=>mb_substr((string)$answer['text'],0,2000),'tool'=>in_array($answer['tool']??null,['catalog','price','stock','order','policy','shipping','checkout'],true)?$answer['tool']:null];
    }
}

final class Metrics
{
    public function __construct(private Store $store){}
    public function snapshot(int $since,int $until): array
    {
        $o=$this->store->db->table('outbox');$m=$this->store->db->table('messages');$a=$this->store->db->table('attributions');
        $row=$this->store->db->one('SELECT COUNT(*) n, SUM(status="sent" OR status="delivered" OR status="read") sent, SUM(status="failed") failed, COALESCE(SUM(cost_minor),0) cost FROM '.$o.' WHERE created_at>=? AND created_at<?',[$since,$until])??[];
        $rev=$this->store->db->one('SELECT COALESCE(SUM(revenue_minor),0) revenue,COUNT(*) conversions FROM '.$a.' WHERE created_at>=? AND created_at<?',[$since,$until])??[];
        return ['messages'=>(int)($row['n']??0),'sent'=>(int)($row['sent']??0),'failed'=>(int)($row['failed']??0),'cost_minor'=>(int)($row['cost']??0),'conversions'=>(int)($rev['conversions']??0),'revenue_minor'=>(int)($rev['revenue']??0),'unknown_inputs'=>[]];
    }
}

final class Privacy
{
    public function __construct(private Store $store,private Config $config){}
    public function purge(int $before): int
    { $n=0;foreach(['messages'=>'created_at','inbox'=>'created_at','audit'=>'at'] as $t=>$column) $n += $this->store->db->exec('DELETE FROM '.$this->store->db->table($t).' WHERE '.$column.'<?',[$before]);return $n; }
    public function eraseContact(int $id,string $actor): int
    { $c=$this->store->contactById($id);if(!$c)return 0;$n=$this->store->db->exec('DELETE FROM '.$this->store->db->table('messages').' WHERE contact_id=?',[$id]);$this->store->db->update('contacts',['bsuid'=>null,'phone_hash'=>null,'phone_enc'=>null,'phone_last4'=>null,'name'=>null,'username'=>null,'updated_at'=>time()],['id'=>$id]);$this->store->audit($actor,'contact.erase','contact',(string)$id);return $n; }
    public function exportContact(int $id): array
    { $c=$this->store->contactById($id);if(!$c)return [];$c['phone_enc']=null;$c['phone_hash']=null;$c['phone_last4']=null;return ['contact'=>$c,'conversations'=>$this->store->db->all('SELECT id,status,mode,unread,last_message_at FROM '.$this->store->db->table('conversations').' WHERE contact_id=?',[$id]),'messages'=>$this->store->db->all('SELECT id,conversation_id,direction,type,body,status,created_at FROM '.$this->store->db->table('messages').' WHERE contact_id=? ORDER BY id',[$id]),'consents'=>$this->store->db->all('SELECT purpose,granted,source,created_at FROM '.$this->store->db->table('consents').' WHERE contact_id=? ORDER BY id',[$id])]; }
}
