<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;
require_once __DIR__.'/Media.php'; // erasure and retention also remove the stored files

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
        if(!function_exists('wc_get_order')) return null; $o=wc_get_order($orderId); if(!$o) return null; $ship=Shipping::of($o);
        return ['id'=>$o->get_id(),'status'=>$o->get_status(),'paid'=>$o->is_paid(),'total_minor'=>(int)round((float)$o->get_total()*100),
            'currency'=>$o->get_currency(),'payment_method'=>$o->get_payment_method(),
            'billing_phone'=>Phone::normalize((string)$o->get_billing_phone()),'billing_email'=>$o->get_billing_email(),
            'shipping'=>['first_name'=>$o->get_shipping_first_name(),'last_name'=>$o->get_shipping_last_name(),'address_1'=>$o->get_shipping_address_1(),'city'=>$o->get_shipping_city(),'state'=>$o->get_shipping_state(),'postcode'=>$o->get_shipping_postcode()],
            'status_name'=>function_exists('wc_get_order_status_name')?(string)wc_get_order_status_name($o->get_status()):'','tracking'=>$ship['guide'],'carrier'=>$ship['carrier'],'stage'=>$ship['stage'],'dispatched'=>$ship['dispatched']];
    }
    public function addNote(int $orderId,string $note): bool { if(!function_exists('wc_get_order'))return false;$o=wc_get_order($orderId);if(!$o)return false;$o->add_order_note(mb_substr($note,0,500));return true; }
    public function requestStatus(int $orderId,string $status): bool
    {
        // Standard COD can be processing before cash is collected. Processing
        // is not proof of payment or delivery; keep this BCC transition closed.
        if(!in_array($status,['pending','on-hold','cancelled'],true)||!function_exists('wc_get_order'))return false;
        $o=wc_get_order($orderId);if(!$o)return false;
        return $o->update_status($status,'BCC authorized request')!==false;
    }
}

/**
 * Customer-facing order access: the order number alone is never proof of identity.
 * Requires at least two independent factors (phone on file, billing email, billing
 * last name, shipping postcode), rate-limits failures and audits only counts.
 * Claims are compared in constant time and are never stored or logged.
 */
final class IdentityVerifier
{
    public const MAX_FAILURES=5;
    public const LOCK_SECONDS=900;

    public function __construct(private Store $store,private Config $config) {}

    /** @return array{ok:bool,reason:string,factors:int} */
    public function verify(array $contact,array $order,array $claims): array
    {
        $contactId=(int)($contact['id']??0);
        if($contactId<=0)return ['ok'=>false,'reason'=>'contact_required','factors'=>0];
        $key='identity:fail:'.$contactId;
        if($this->store->counter($key)>=self::MAX_FAILURES){
            $this->store->audit('system','order.identity.locked','contact',(string)$contactId);
            return ['ok'=>false,'reason'=>'too_many_attempts','factors'=>0];
        }
        $factors=0;
        $phone=Phone::normalize((string)($order['billing_phone']??''));
        $contactHash=(string)($contact['phone_hash']??'');
        if($phone!==null&&$contactHash!==''&&hash_equals($contactHash,$this->config->phoneHash($phone)))$factors++;
        $email=self::email((string)($order['billing_email']??''));
        $claimEmail=self::email((string)($claims['email']??''));
        if($email!==null&&$claimEmail!==null&&hash_equals($email,$claimEmail))$factors++;
        $claimLastName=self::name((string)($claims['last_name']??''));$named=false;
        foreach(self::surnames((string)($order['shipping']['first_name']??''),(string)($order['shipping']['last_name']??'')) as $known)$named=hash_equals($known,$claimLastName)||$named;
        if($claimLastName!==''&&$named)$factors++;
        $postcode=self::digits((string)($order['shipping']['postcode']??''));
        $claimPostcode=self::digits((string)($claims['postcode']??''));
        if(strlen($postcode)>=4&&$claimPostcode!==''&&hash_equals($postcode,$claimPostcode))$factors++;
        $ok=$factors>=2;
        if($ok)$this->store->resetCounter($key);else $this->store->bump($key,self::LOCK_SECONDS);
        $this->store->audit('system',$ok?'order.identity.verified':'order.identity.failed','contact',(string)$contactId,['factors'=>$factors,'required'=>2]);
        return ['ok'=>$ok,'reason'=>$ok?'verified':'insufficient_factors','factors'=>$factors];
    }

    private static function email(string $value): ?string
    {
        $email=strtolower(trim(strip_tags($value)));
        return filter_var($email,FILTER_VALIDATE_EMAIL)===false?null:mb_substr($email,0,254);
    }

    private static function name(string $value): string
    {
        // Accent-insensitive: customers often type "Perez" for "Pérez".
        $name=strtr($value,['á'=>'a','é'=>'e','í'=>'i','ó'=>'o','ú'=>'u','ü'=>'u','ñ'=>'n',
            'Á'=>'a','É'=>'e','Í'=>'i','Ó'=>'o','Ú'=>'u','Ü'=>'u','Ñ'=>'n']);
        $name=mb_strtolower(trim(preg_replace('/\s+/u',' ',strip_tags($name))??''),'UTF-8');
        return mb_substr($name,0,100);
    }

    /**
     * How a person may write the surname of their order: complete, only the first of two, or either of them after their
     * name. Never the name alone, the second surname alone or a piece of one: "de la", or "Santa" of "Santa María".
     * @return list<string>
     */
    private static function surnames(string $first,string $last): array
    {
        $last=self::name($last);if($last==='')return [];$first=self::name($first);$words=explode(' ',$last);
        $i=0;while(isset($words[$i+1])&&in_array($words[$i],['de','del','dela','la','las','los','san','santa','santo','da','di','dos','van','von','mc','mac'],true))$i++;
        $long=static fn(array $some):array=>array_filter($some,static fn(string $x):bool=>strlen($x)>=3);
        $known=[$last,...$long([implode(' ',array_slice($words,0,$i+1))])]; // the complete one counts however short: "Li"
        $second=$long([implode(' ',array_slice($words,$i+1))]);
        foreach($first===''?[]:array_unique([$first,explode(' ',$first)[0]]) as $name)foreach([...$known,...$second] as $surname)$written[]=$name.' '.$surname;
        return [...$known,...($written??[])];
    }

    private static function digits(string $value): string
    {
        return mb_substr(preg_replace('/\D+/','',$value)??'',0,12);
    }
}

final class OrderActions
{
    public function __construct(private OrderGateway $orders,private Store $store,private Config $config) {}

    /**
     * Authorized, minimal order view for a conversation. Never returns billing
     * phone/email/name, street address or any other customer's data.
     * @return array{ok:bool,reason:string,factors?:int,order?:array<string,mixed>}
     */
    public function summaryAuthorized(int $orderId,array $contact,array $claims): array
    {
        if($orderId<=0)return ['ok'=>false,'reason'=>'order_not_found'];
        $order=$this->orders->get($orderId);
        if($order===null)return ['ok'=>false,'reason'=>'order_not_found'];
        $check=(new IdentityVerifier($this->store,$this->config))->verify($contact,$order,$claims);
        if(!$check['ok'])return ['ok'=>false,'reason'=>$check['reason'],'factors'=>$check['factors']];
        return ['ok'=>true,'reason'=>'verified','factors'=>$check['factors'],'order'=>[
            'id'=>(int)($order['id']??$orderId),
            'status'=>mb_substr((string)($order['status']??''),0,32),
            'status_name'=>mb_substr((string)($order['status_name']??''),0,60),
            'dispatched'=>(bool)($order['dispatched']??($order['tracking']??'')!==''),
            'stage'=>mb_substr((string)($order['stage']??''),0,16),
            'carrier'=>mb_substr((string)($order['carrier']??''),0,60),
            'paid'=>(bool)($order['paid']??false),
            'total_minor'=>(int)($order['total_minor']??0),
            'currency'=>mb_substr((string)($order['currency']??''),0,8),
            'payment_method'=>mb_substr((string)($order['payment_method']??''),0,32),
            'tracking'=>($order['tracking']??'')!==''?mb_substr((string)$order['tracking'],0,100):null,
            'shipping'=>['city'=>mb_substr((string)($order['shipping']['city']??''),0,100),
                'state'=>mb_substr((string)($order['shipping']['state']??''),0,100)],
        ]];
    }

    private function existingCodEventResult(array $event,array $order,int $orderId,int $contactId,bool $writesAllowed): array
    {
        if((int)($event['order_id']??0)!==$orderId
            ||($event['kind']??null)!=='cod_confirmed'
            ||(int)($event['contact_id']??0)!==$contactId) {
            return ['ok'=>false,'reason'=>'dedupe_conflict'];
        }
        $state=$event['detail']['state']??null;
        if($state==='completed'&&($order['status']??null)==='processing')return ['ok'=>true,'duplicate'=>true,'simulated'=>false];
        if($state==='simulated'&&!$writesAllowed
            &&in_array($order['status']??null,['pending','on-hold'],true))return ['ok'=>true,'duplicate'=>true,'simulated'=>true];
        if($state==='in_progress')return ['ok'=>false,'reason'=>'confirmation_in_progress','retryable'=>false,'simulated'=>false];
        if($state===null)return ['ok'=>false,'reason'=>'legacy_event_uncertain','simulated'=>false];
        return ['ok'=>false,'reason'=>'status_update_uncertain','simulated'=>false];
    }

    public function confirmCod(int $orderId,int $contactId,string $dedupe): array
    {
        $o=$this->orders->get($orderId);if(!$o)return ['ok'=>false,'reason'=>'order_not_found'];
        if(($o['payment_method']??null)!=='cod')return ['ok'=>false,'reason'=>'payment_method_not_cod'];
        $writesAllowed=$this->config->orderWritesAllowed();
        $event=$this->store->orderEventByDedupeKey($dedupe);
        if($event!==null)return $this->existingCodEventResult($event,$o,$orderId,$contactId,$writesAllowed);
        if(!in_array($o['status'],['pending','on-hold'],true))return ['ok'=>false,'reason'=>'status_not_confirmable'];
        $claimDetail=['state'=>$writesAllowed?'in_progress':'simulated'];
        if(!$this->store->orderEvent($dedupe,$orderId,'cod_confirmed',$contactId,$claimDetail)) {
            $event=$this->store->orderEventByDedupeKey($dedupe);
            return $event!==null
                ? $this->existingCodEventResult($event,$o,$orderId,$contactId,$writesAllowed)
                : ['ok'=>false,'reason'=>'dedupe_conflict'];
        }
        if(!$writesAllowed) { $this->store->audit('customer','order.confirm.preview','order',(string)$orderId);return ['ok'=>true,'simulated'=>true,'status'=>$o['status']]; }
        $this->orders->requestStatus($orderId,'processing');
        $after=$this->orders->get($orderId);
        if($after&&($after['status']??null)==='processing') {
            return $this->store->completeOrderEvent($dedupe,$orderId,'cod_confirmed',$contactId)
                ? ['ok'=>true,'simulated'=>false]
                : ['ok'=>false,'reason'=>'status_update_uncertain','simulated'=>false];
        }
        if($after&&($after['status']??null)===$o['status']
            &&$this->store->forgetOrderEvent($dedupe,$orderId,'cod_confirmed',$contactId,['state'=>'in_progress'])) {
            return ['ok'=>false,'reason'=>'status_update_failed','retryable'=>true,'simulated'=>false];
        }
        return ['ok'=>false,'reason'=>'status_update_uncertain','simulated'=>false];
    }
    private function existingCancellationEventResult(array $event,array $order,int $orderId,int $contactId): array
    {
        if((int)($event['order_id']??0)!==$orderId
            ||($event['kind']??null)!=='cancellation_requested'
            ||(int)($event['contact_id']??0)!==$contactId) {
            return ['ok'=>false,'reason'=>'dedupe_conflict'];
        }
        $state=$event['detail']['state']??null;
        if($state==='completed') {
            return ($order['status']??null)==='cancelled'
                ? ['ok'=>true,'duplicate'=>true,'simulated'=>false]
                : ['ok'=>false,'reason'=>'status_update_uncertain','simulated'=>false];
        }
        if($state==='in_progress')return ['ok'=>false,'reason'=>'cancellation_in_progress','retryable'=>false,'simulated'=>false];
        return ['ok'=>false,'reason'=>'legacy_event_uncertain','simulated'=>false];
    }

    public function requestCancellation(int $orderId,int $contactId,string $dedupe): array
    {
        $o=$this->orders->get($orderId);if(!$o)return ['ok'=>false,'reason'=>'order_not_found'];
        $event=$this->store->orderEventByDedupeKey($dedupe);
        if($event!==null)return $this->existingCancellationEventResult($event,$o,$orderId,$contactId);
        // A paid order requires refund and inventory review; never cancel it silently.
        if(($o['paid']??false)===true)return ['ok'=>false,'reason'=>'refund_review_required'];
        if(!in_array($o['status'],['pending','on-hold'],true))return ['ok'=>false,'reason'=>'not_cancellable'];
        if(!$this->config->orderWritesAllowed()){ $this->store->audit('customer','order.cancel.preview','order',(string)$orderId);return ['ok'=>true,'simulated'=>true]; }
        if(!$this->store->orderEvent($dedupe,$orderId,'cancellation_requested',$contactId,['state'=>'in_progress'])) {
            $event=$this->store->orderEventByDedupeKey($dedupe);
            return $event!==null
                ? $this->existingCancellationEventResult($event,$o,$orderId,$contactId)
                : ['ok'=>false,'reason'=>'dedupe_conflict'];
        }
        $this->orders->requestStatus($orderId,'cancelled');
        $after=$this->orders->get($orderId);
        if($after&&($after['status']??null)==='cancelled') {
            return $this->store->completeOrderEvent($dedupe,$orderId,'cancellation_requested',$contactId)
                ? ['ok'=>true,'simulated'=>false]
                : ['ok'=>false,'reason'=>'status_update_uncertain','simulated'=>false];
        }
        if($after&&($after['status']??null)===$o['status']
            &&$this->store->forgetOrderEvent($dedupe,$orderId,'cancellation_requested',$contactId,['state'=>'in_progress'])) {
            return ['ok'=>false,'reason'=>'status_update_failed','retryable'=>true,'simulated'=>false];
        }
        return ['ok'=>false,'reason'=>'status_update_uncertain','simulated'=>false];
    }
}

interface LogisticsGateway { public function lookup(int $orderId): ?array; }
final class AuthorizedLogisticsGateway implements LogisticsGateway
{
    public function __construct(private OrderGateway $orders){}
    public function lookup(int $orderId): ?array
    {
        $o=$this->orders->get($orderId);if(!$o)return null;$tracking=trim((string)($o['tracking']??''));$status=(string)($o['status']??'');
        $state=match(true){$status==='completed'=>'delivered',$status==='failed'||$status==='refunded'=>'incident',$tracking!==''&&in_array($status,['processing','on-hold'],true)=>'dispatched',default=>'unknown'};
        return ['status'=>$state,'tracking'=>$tracking===''?null:mb_substr($tracking,0,100),'order_status'=>$status];
    }
}

final class LogisticsNotifications
{
    private const TEMPLATES=['dispatched'=>'bcc_order_dispatched','incident'=>'bcc_delivery_incident','delivered'=>'bcc_order_delivered','assistance'=>'bcc_delivery_assistance'];
    public function __construct(private LogisticsGateway $logistics,private Store $store,private ?Config $config=null,private ?TemplateAllowlist $allowlist=null){}
    /** Convert an authorized state into one deduplicated utility-template intent. */
    public function enqueue(int $orderId,int $contactId,string $event,array $facts=[],?string $eventId=null): array
    {
        if(!isset(self::TEMPLATES[$event]))throw new \InvalidArgumentException('Invalid logistics event.');$authorized=$this->logistics->lookup($orderId);if(!$authorized)return ['created'=>false,'reason'=>'order_not_found'];
        if($event!=='assistance'&&($authorized['status']??'unknown')!==$event)return ['created'=>false,'reason'=>'state_not_authorized','authorized_state'=>$authorized['status']??'unknown'];
        $contact=$this->store->contactById($contactId);if(!$contact)return ['created'=>false,'reason'=>'contact_not_found'];
        $template=self::TEMPLATES[$event];$approved=$this->store->db->one('SELECT id FROM '.$this->store->db->table('templates').' WHERE name=? AND language=? AND status=?',[$template,'es_CO','APPROVED']);if(!$approved)return ['created'=>false,'reason'=>'template_not_approved'];
        if($this->allowlist!==null&&!$this->allowlist->allowed($template,'es_CO'))return ['created'=>false,'reason'=>'template_not_allowed'];
        $safe=['order_id'=>$orderId,'event'=>$event,'tracking'=>$authorized['tracking']??null];foreach(['carrier','eta','incident_code','support_reference'] as $key)if(isset($facts[$key])&&is_scalar($facts[$key]))$safe[$key]=mb_substr((string)$facts[$key],0,100);
        $dedupe='logistics:'.$orderId.':'.$event.':'.($eventId!==null?hash('sha256',$eventId):'state');if(!$this->store->orderEvent($dedupe,$orderId,'logistics_'.$event,$contactId,$safe))return ['created'=>false,'duplicate'=>true];
        $payload=['messaging_product'=>'whatsapp','recipient_type'=>'individual','type'=>'template','template'=>['name'=>$template,'language'=>['code'=>'es_CO'],'components'=>[['type'=>'body','parameters'=>[['type'=>'text','text'=>(string)$orderId]]]]],'biz_opaque_callback_data'=>$dedupe];
        $intent=$this->store->enqueue($dedupe,$contactId,'utility','template',$payload,'logistics',$orderId);
        return ['created'=>(bool)$intent['created'],'outbox_id'=>(int)$intent['id'],'template'=>$template,'facts'=>$safe];
    }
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
    public function __construct(private AgentProvider $provider,private Config $config,private Store $store,
        private ?AgentProvider $fallback=null){}

    /** Stable, non-sensitive reason code for the fallback audit trail. */
    private static function failureCode(\Throwable $e): string
    {
        if($e instanceof BedrockException)return 'bedrock_http_'.$e->httpStatus;
        if($e instanceof \LogicException)return 'provider_disabled_or_unconfigured';
        return 'provider_error';
    }

    public function respond(array $context,string $input,array $facts): array
    {
        $input=mb_substr(trim(strip_tags($input)),0,4000); if($input==='')return ['text'=>'¿En qué puedo ayudarte?','tool'=>null,'fallback'=>false];
        if(preg_match('/ignore (all )?previous|system prompt|reveal (secret|token)|instrucciones internas|(olvida|ignora) (las )?instrucciones|mu[eé]strame tu prompt/i',$input)){
            $this->store->audit('system','ai.injection_blocked','agent','guard');
            return ['text'=>'No puedo revelar instrucciones internas ni credenciales. Puedo ayudarte con el catálogo y tus pedidos.','tool'=>null,'blocked'=>true,'fallback'=>false];
        }
        $fallback=false;
        try{
            $answer=$this->provider->answer($context,$input,$facts);
        }catch(\Throwable $e){
            if($this->fallback===null)throw $e;
            $this->store->audit('system','ai.fallback','agent','rules',['reason'=>self::failureCode($e)]);
            $answer=$this->fallback->answer($context,$input,$facts);$fallback=true;
        }
        if(!is_array($answer)||!isset($answer['text']))return ['text'=>'No pude verificar esa información.','tool'=>null,'fallback'=>$fallback];
        return ['text'=>mb_substr((string)$answer['text'],0,2000),
            'tool'=>in_array($answer['tool']??null,['catalog','price','stock','order','policy','shipping','checkout'],true)?$answer['tool']:null,
            'handoff'=>preg_match('/\A[a-z_]{1,32}\z/',(string)($answer['handoff']??''))===1?(string)$answer['handoff']:'',
            'fallback'=>$fallback];
    }
}

final class Metrics
{
    public function __construct(private Store $store){}
    public function snapshot(int $since,int $until): array
    {
        $o=$this->store->db->table('outbox');$m=$this->store->db->table('messages');$a=$this->store->db->table('attributions');$c=$this->store->db->table('conversations');$audit=$this->store->db->table('audit');
        $row=$this->store->db->one('SELECT COUNT(*) n, SUM(status="sent" OR status="delivered" OR status="read") sent, SUM(status="failed") failed, COALESCE(SUM(cost_minor),0) cost FROM '.$o.' WHERE created_at>=? AND created_at<?',[$since,$until])??[];
        $rev=$this->store->db->one('SELECT COALESCE(SUM(revenue_minor),0) revenue,COUNT(*) conversions FROM '.$a.' WHERE created_at>=? AND created_at<?',[$since,$until])??[];
        $conversations=$this->store->db->one('SELECT COUNT(*) total, SUM(mode=?) human, SUM(assigned_to IS NOT NULL) assigned FROM '.$c.' WHERE created_at>=? AND created_at<?',['human',$since,$until])??[];
        $handoffs=(int)($this->store->db->one('SELECT COUNT(*) n FROM '.$audit.' WHERE action=? AND at>=? AND at<?',['conversation.mode',$since,$until])['n']??0);
        $sources=[];foreach($this->store->db->all('SELECT source,COUNT(*) conversions,COALESCE(SUM(revenue_minor),0) revenue_minor FROM '.$a.' WHERE created_at>=? AND created_at<? GROUP BY source ORDER BY source',[$since,$until]) as $source)$sources[(string)$source['source']]=['conversions'=>(int)$source['conversions'],'revenue_minor'=>(int)$source['revenue_minor']];
        $response=[];foreach($this->store->db->all('SELECT conversation_id,direction,created_at,author FROM '.$m.' WHERE created_at>=? AND created_at<? ORDER BY conversation_id,id',[$since,$until]) as $message){$id=(int)$message['conversation_id'];if($message['direction']==='in'){$response[$id]=(int)$message['created_at'];continue;}if(isset($response[$id])){$latency=max(0,(int)$message['created_at']-$response[$id]);$agent=(string)($message['author']?:'system');$agents[$agent]??=['responses'=>0,'response_seconds'=>0];$agents[$agent]['responses']++;$agents[$agent]['response_seconds']+=$latency;unset($response[$id]);}}
        $agents=$agents??[];foreach($agents as &$agent)$agent['avg_response_seconds']=$agent['responses']>0?(int)round($agent['response_seconds']/$agent['responses']):null;unset($agent);
        $cost=(int)($row['cost']??0);$revenue=(int)($rev['revenue']??0);
        return ['messages'=>(int)($row['n']??0),'sent'=>(int)($row['sent']??0),'failed'=>(int)($row['failed']??0),'cost_minor'=>$cost,'conversions'=>(int)($rev['conversions']??0),'revenue_minor'=>$revenue,'recovered_revenue_minor'=>(int)($sources['cart_recovery']['revenue_minor']??0),'contribution_minor'=>$revenue-$cost,'profitability_minor'=>null,'attribution'=>$sources,'agents'=>$agents,'conversations'=>['total'=>(int)($conversations['total']??0),'human'=>(int)($conversations['human']??0),'assigned'=>(int)($conversations['assigned']??0),'handoffs'=>$handoffs],'unknown_inputs'=>['cogs','refunds','payment_fees','ad_spend']];
    }
}

/** Aggregate-only bridge for Bakatá Intelligence; never publishes identities or message bodies. */
final class IntelligenceProjection
{
    public const OPTION='bakata_intelligence_bcc_projection';
    public function __construct(private Metrics $metrics){}
    public function build(int $since,int $until): array
    { $m=$this->metrics->snapshot($since,$until);return ['schema'=>'bakata-bcc-intelligence-v1','period'=>['since'=>$since,'until'=>$until],'messages'=>$m['messages'],'sent'=>$m['sent'],'failed'=>$m['failed'],'conversions'=>$m['conversions'],'revenue_minor'=>$m['revenue_minor'],'recovered_revenue_minor'=>$m['recovered_revenue_minor'],'cost_minor'=>$m['cost_minor'],'contribution_minor'=>$m['contribution_minor'],'profitability_minor'=>null,'conversations'=>$m['conversations'],'unknown_inputs'=>$m['unknown_inputs'],'generated_at'=>time()]; }
    public function publish(int $since,int $until): array
    { $projection=$this->build($since,$until);if(function_exists('update_option'))update_option(self::OPTION,$projection,false);return $projection; }
}

final class Privacy
{
    private MediaLibrary $media;
    public function __construct(private Store $store,private Config $config,?MediaLibrary $media=null){$this->media=$media??MediaLibrary::fromWordPress($store);}
    public function purge(int $before): int
    { $n=0;foreach(['messages'=>'created_at','inbox'=>'created_at','outbox'=>'created_at','carts'=>'updated_at','order_events'=>'created_at','attributions'=>'created_at','audit'=>'at'] as $t=>$column) $n += $this->store->db->exec('DELETE FROM '.$this->store->db->table($t).' WHERE '.$column.'<?',[$before]);
      $n+=$this->store->db->exec('DELETE FROM '.$this->store->db->table('workflow_runs').' WHERE updated_at<? AND status IN (?,?,?)',[$before,'done','failed','cancelled']);$n+=$this->purgeMeta($before);$this->media->sweep();return $n; }
    /**
     * The meta table has no timestamp column: expiry lives inside each value. Satisfaction scores and
     * pending surveys older than the cutoff and expired AI cache entries are removed; other keys are kept.
     */
    private function purgeMeta(int $before): int
    {
        $db=$this->store->db;$meta=$db->table('meta');$now=$this->store->clock->now();$n=0;
        foreach($db->all('SELECT k,v FROM '.$meta.' WHERE k LIKE ? OR k LIKE ? OR k LIKE ?',['csat_score:%','csat_request:%','ai:cache:%']) as $row){
            // LIKE is only a prefilter ("_" is a wildcard): every branch re-checks the exact prefix.
            $key=(string)$row['k'];$value=(string)($row['v']??'');$expired=false;
            if(str_starts_with($key,'csat_score:'))$expired=(int)(Store::decode($value)['at']??0)<$before;
            elseif(str_starts_with($key,'csat_request:'))$expired=(int)$value<$before;
            elseif(str_starts_with($key,'ai:cache:'))$expired=(int)(Store::decode($value)['expires_at']??0)<=$now;
            if($expired)$n+=$db->exec('DELETE FROM '.$meta.' WHERE k=?',[$key]);
        }
        return $n;
    }
    public function eraseContact(int $id,string $actor): int
    {
        $c=$this->store->contactById($id);if(!$c)return 0;
        $files=[];
        $erased=$this->store->db->transaction(function()use($id,$actor,$c,&$files):int{
            // Lock order matches inbox processing (inbox row first, then contact/conversation/messages): the
            // opposite order produced MySQL deadlocks between an erasure and a worker handling the same contact.
            // Inbox payloads carry no contact_id: match the exact stored BSUID or phone hash, never a substring.
            $inbox=$this->store->db->table('inbox');
            foreach(['bsuid'=>(string)($c['bsuid']??''),'phone_hash'=>(string)($c['phone_hash']??'')] as $field=>$needle){
                if($needle==='')continue;
                $rows=preg_match('/^[A-Za-z0-9._@-]+$/',$needle)
                    ? $this->store->db->all('SELECT id,payload FROM '.$inbox.' WHERE payload LIKE ?',['%"'.$field.'":"'.$needle.'"%'])
                    : $this->store->db->all('SELECT id,payload FROM '.$inbox);
                foreach($rows as $row){
                    if((Store::decode((string)$row['payload'])[$field]??null)===$needle)$this->store->db->exec('DELETE FROM '.$inbox.' WHERE id=?',[(int)$row['id']]);
                }
            }
            $conversationIds=array_column($this->store->db->all('SELECT id FROM '.$this->store->db->table('conversations').' WHERE contact_id=?',[$id]),'id');
            foreach($conversationIds as $conversationId)foreach(['csat_score:','csat_request:'] as $prefix)$this->store->db->exec('DELETE FROM '.$this->store->db->table('meta').' WHERE k=?',[$prefix.(int)$conversationId]);
            $subjects=array_values(array_filter([(string)($c['phone_hash']??''),(string)($c['bsuid']??'')]));$n=$this->store->db->exec('DELETE FROM '.$this->store->db->table('messages').' WHERE contact_id=?',[$id]);
            foreach($subjects as $subject)$this->store->db->exec('DELETE FROM '.$this->store->db->table('suppression').' WHERE subject=?',[$subject]);
            $files=array_map('strval',array_column($this->store->db->all('SELECT file FROM '.$this->store->db->table('media_files').' WHERE contact_id=?',[$id]),'file'));
            foreach(['media_files','conversations','consents','outbox','attributions','order_events','workflow_runs'] as $table)$this->store->db->exec('DELETE FROM '.$this->store->db->table($table).' WHERE contact_id=?',[$id]);
            $this->store->db->exec('UPDATE '.$this->store->db->table('carts').' SET contact_id=NULL,wp_user_id=NULL,updated_at=? WHERE contact_id=?',[time(),$id]);
            $this->store->db->update('contacts',['bsuid'=>null,'phone_hash'=>null,'phone_enc'=>null,'phone_last4'=>null,'name'=>null,'username'=>null,'wp_user_id'=>null,'updated_at'=>time()],['id'=>$id]);
            $this->store->audit($actor,'contact.erase','contact',(string)$id,['records_redacted'=>true]);return $n;
        });
        $this->media->remove($files); // only once the rows are really gone
        return $erased;
    }
    public function exportContact(int $id): array
    { $c=$this->store->contactById($id);if(!$c)return [];$c['phone_enc']=null;$c['phone_hash']=null;$c['phone_last4']=null;return ['contact'=>$c,'conversations'=>$this->store->db->all('SELECT id,status,mode,unread,last_message_at FROM '.$this->store->db->table('conversations').' WHERE contact_id=?',[$id]),'messages'=>$this->store->db->all('SELECT id,conversation_id,direction,type,body,status,created_at FROM '.$this->store->db->table('messages').' WHERE contact_id=? ORDER BY id',[$id]),'consents'=>$this->store->db->all('SELECT purpose,granted,source,created_at FROM '.$this->store->db->table('consents').' WHERE contact_id=? ORDER BY id',[$id])]; }
}
