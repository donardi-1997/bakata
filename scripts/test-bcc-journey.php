<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Outbox.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Automation.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Assist.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Catalog.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Inbound.php';
use Bakata\Core\WhatsApp\{Agent,BudgetGuard,CatalogGateway,CatalogResponder,CircuitBreaker,CommerceAgent,Config,Dispatcher,EscalationPolicy,FaqResponder,FixedClock,GroundedRecommender,InboundProcessor,IntentEngine,Migrator,OrderActions,OrderGateway,PdoDb,Policy,Privacy,RuleBasedAgent,Satisfaction,SecureOrderLookup,SimulatedSender,Store};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC journey: '.$label);}

final class JourneyOrders implements OrderGateway
{
    public array $orders=[9=>['id'=>9,'status'=>'processing','paid'=>true,'total_minor'=>4590000,'currency'=>'COP','payment_method'=>'cod',
        'billing_phone'=>'573001112233','billing_email'=>'cliente@example.com',
        'shipping'=>['first_name'=>'Ana','last_name'=>'Pérez','address_1'=>'Calle 1','city'=>'Bogotá','state'=>'Cundinamarca','postcode'=>'110111'],
        'tracking'=>'TRK-9']];
    public function get(int $orderId):?array{return $this->orders[$orderId]??null;}
    public function addNote(int $orderId,string $note):bool{return true;}
    public function requestStatus(int $orderId,string $status):bool{return true;}
}
final class JourneyCatalog implements CatalogGateway
{
    public function product(int $productId):?array{return null;}
    public function search(string $query,int $limit=5):array{return [];}
}

$db=PdoDb::memory();$clock=new FixedClock(1700000000);
$config=new Config(['auto_reply'=>true,'monthly_budget_minor'=>100000],
    static fn(string $n):?string=>$n==='HASH_KEY'?'journey-key':null);
(new Migrator($db))->migrate();
$store=new Store($db,$clock,$config);
// A contact already linked to a customer/order file keeps its phone hash;
// webhook payloads themselves never persist the phone number.
$store->contact('CO.journey','573001112233','Ana');
$policy=new Policy($store,$config,$clock);
$faq=new FaqResponder([['id'=>'envio','keywords'=>['envío','entrega'],'answer'=>'Tu pedido llega en 3 a 5 días hábiles.']]);
$catalog=new CatalogResponder(new JourneyCatalog(),new GroundedRecommender($config));
$lookup=new SecureOrderLookup(new OrderActions(new JourneyOrders(),$store,$config));
$agent=new Agent(new CommerceAgent(new IntentEngine(),$catalog,$faq,new RuleBasedAgent(),$lookup),$config,$store,new RuleBasedAgent());
$csat=new Satisfaction($store,$clock);
$inbound=new InboundProcessor($store,$config,$policy,$agent,null,$csat);

function deliver(InboundProcessor $inbound,Store $store,string $key,string $wamid,string $text): void
{
    $accepted=$inbound->accept(['kind'=>'message','key'=>$key,'wamid'=>$wamid,'bsuid'=>'CO.journey','phone'=>'573001112233','type'=>'text','text'=>$text]);
    co($accepted===true,'event accepted: '.$key);
    foreach($store->claim('inbox',10) as $job)$inbound->processOne($job);
}
function lastOut(Store $store): ?array
{
    foreach(array_reverse($store->history(1,100)) as $row)if($row['direction']==='out')return $row;
    return null;
}

// 1. FAQ answer becomes a supervised draft and one queued service intent.
deliver($inbound,$store,'msg:1','wamid.1','Hola, ¿cuánto tarda el envío?');
$draft=lastOut($store);
co($draft!==null&&$draft['status']==='queued'&&str_contains((string)$draft['body'],'3 a 5 días'),'FAQ draft');
$outbox=$db->all('SELECT * FROM '.$db->table('outbox'));
co(count($outbox)===1&&$outbox[0]['purpose']==='service'&&$outbox[0]['status']==='queued','one queued service intent');

// 2. The gated dispatcher sends it and a delivery receipt advances the state.
$sender=new SimulatedSender();
$dispatcher=new Dispatcher($store,$policy,$config,$clock,$sender,new CircuitBreaker($store,$config,$clock),new BudgetGuard($store,$config));
$run=$dispatcher->run();
co($run['sent']===1&&count($sender->sent)===1,'simulated dispatch');
$sent=$store->outbox((int)$outbox[0]['id']);
co($sent['status']==='sent'&&$sent['wamid']!==null,'outbox sent with provider id');
co(lastOut($store)['status']==='sent','linked history tracks dispatch');
$applied=$store->applyStatus(['wamid'=>$sent['wamid'],'status'=>'delivered','opaque'=>null,'errors'=>[]]);
co(($applied['status']??'')==='delivered','delivery receipt applied');
$applied=$store->applyStatus(['wamid'=>$sent['wamid'],'status'=>'sent','opaque'=>null,'errors'=>[]]);
co(($applied['status']??'')==='delivered','out-of-order receipt does not downgrade');

// 3. Verified order lookup requires identity and returns only authorized facts.
deliver($inbound,$store,'msg:2','wamid.2','pedido 9');
co(str_contains((string)lastOut($store)['body'],'correo usado en la compra')&&!str_contains((string)lastOut($store)['body'],'TRK-9'),'order data withheld without identity');
deliver($inbound,$store,'msg:3','wamid.3','pedido 9 correo cliente@example.com');
$orderDraft=(string)lastOut($store)['body'];
co(str_contains($orderDraft,'en procesamiento')&&str_contains($orderDraft,'TRK-9')&&str_contains($orderDraft,'$45.900'),'verified order facts');
co(str_contains($orderDraft,'no confirma despacho ni entrega')&&str_contains($orderDraft,'no confirma que el dinero haya sido recibido'),'order status and guide never prove payment or delivery');
co(!str_contains($orderDraft,'cliente@example.com')&&!str_contains($orderDraft,'Calle 1'),'no private identity fields');

// 4. A complaint escalates to human attention and stops AI drafts.
$classification=(new IntentEngine())->classify('No llegó mi pedido, pésimo servicio');
co($classification['intent']==='complaint'&&$classification['category']==='delivery','complaint classified');
$escalation=new EscalationPolicy($config);
co($escalation->apply($store,1,$escalation->decide($classification),'system')===true,'handoff applied');
co($store->conversationById(1)['mode']==='human','conversation is human');
$before=count($store->history(1));
deliver($inbound,$store,'msg:4','wamid.4','otra pregunta');
co(count($store->history(1))===$before+1,'human mode adds no AI draft');

// 5. Pause stops processing; resuming restores drafts.
$store->setMode(1,'paused',null,'operator');
$before=count($store->history(1));
deliver($inbound,$store,'msg:5','wamid.5','sigo esperando');
co(count($store->history(1))===$before+1,'paused adds no AI draft');
$store->setMode(1,'ai',null,'operator');
deliver($inbound,$store,'msg:6','wamid.6','¿cuánto tarda el envío?');
co(lastOut($store)['status']==='queued','resumed replies queue again');

// 5b. A pending satisfaction survey consumes the rating without an AI reply.
$csat->request(1);
$before=count($store->history(1));
deliver($inbound,$store,'msg:csat','wamid.csat','5');
co(count($store->history(1))===$before+1,'rating adds no AI draft');
$aggregate=$csat->aggregate(0,$clock->now()+1);
co($aggregate['responses']===1&&$aggregate['average']===5.0,'rating aggregated');

// 6. Duplicate webhook events are rejected before processing.
$duplicate=['kind'=>'message','key'=>'msg:7','wamid'=>'wamid.7','bsuid'=>'CO.journey','phone'=>'573001112233','type'=>'text','text'=>'hola'];
co($inbound->accept($duplicate)===true&&$inbound->accept($duplicate)===false,'duplicate receipt rejected');
foreach($store->claim('inbox',10) as $job)$inbound->processOne($job);
co($store->claim('inbox',10)===[] ,'nothing left to process');

// 7. Privacy erasure removes identity and conversation content.
(new Privacy($store,$config))->eraseContact(1,'journey');
co($store->contactById(1)['bsuid']===null&&$store->contactById(1)['phone_hash']===null,'contact anonymized');
co((int)$db->one('SELECT COUNT(*) n FROM '.$db->table('messages').' WHERE contact_id=1')['n']===0,'messages erased');

echo "BCC journey E2E: OK\n";
