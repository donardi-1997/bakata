<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Assist.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Catalog.php';
use Bakata\Core\WhatsApp\{CatalogGateway,CatalogResponder,CommerceAgent,Config,FaqResponder,FixedClock,GroundedRecommender,IdentityVerifier,IntentEngine,Migrator,OrderActions,OrderGateway,PdoDb,RuleBasedAgent,SecureOrderLookup,Store};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC order lookup: '.$label);}

final class LookupOrderGateway implements OrderGateway
{
    public array $orders=[
        9=>['id'=>9,'status'=>'processing','paid'=>true,'total_minor'=>4590000,'currency'=>'COP','payment_method'=>'cod',
            'billing_phone'=>'573001112233','billing_email'=>'cliente@example.com',
            'shipping'=>['first_name'=>'Ana','last_name'=>'Pérez','address_1'=>'Calle 1','city'=>'Bogotá','state'=>'Cundinamarca','postcode'=>'110111'],
            'tracking'=>'TRK-9'],
        10=>['id'=>10,'status'=>'pending','paid'=>false,'total_minor'=>120000,'currency'=>'COP','payment_method'=>'cod',
            'billing_phone'=>'573009998877','billing_email'=>'otra@example.com',
            'shipping'=>['first_name'=>'Luis','last_name'=>'Gómez','address_1'=>'Carrera 9','city'=>'Medellín','state'=>'Antioquia','postcode'=>'050001'],
            'tracking'=>''],
    ];
    public function get(int $orderId):?array{return $this->orders[$orderId]??null;}
    public function addNote(int $orderId,string $note):bool{return true;}
    public function requestStatus(int $orderId,string $status):bool{return true;}
}
final class EmptyCatalog implements CatalogGateway
{
    public function product(int $productId):?array{return null;}
    public function search(string $query,int $limit=5):array{return [];}
}

$db=PdoDb::memory();$clock=new FixedClock(1700000000);
$cfg=new Config([],static fn(string $n):?string=>$n==='HASH_KEY'?'order-lookup-key':null);
(new Migrator($db))->migrate();
$store=new Store($db,$clock,$cfg);
$ana=$store->contact('CO.ana','573001112233','Ana');
$lookup=new SecureOrderLookup(new OrderActions(new LookupOrderGateway(),$store,$cfg));

// Only explicit claims are parsed.
$claims=SecureOrderLookup::claims('pedido 9 correo Ana@Example.com apellido: Pérez código postal 110111');
co($claims['email']==='ana@example.com'&&$claims['last_name']==='Pérez'&&$claims['postcode']==='110111','explicit claims parsed');
co(SecureOrderLookup::claims('pedido 9')===[],'no claims are guessed');

// Unverified: request missing claims and reveal nothing about the order.
$result=$lookup->answer(9,$ana,'pedido 9');
co($result['verified']===false&&str_contains($result['text'],'correo usado en la compra'),'asks for identity without order data');
foreach(['en procesamiento','processing','TRK-9','45.900','4590000'] as $private)co(!str_contains($result['text'],$private),'withholds '.$private);

// Wrong claims: the denial is identical for an existing and a missing order.
$wrong=$lookup->answer(9,$ana,'pedido 9 correo otra@example.com apellido: Gómez');
$missing=$lookup->answer(999,$ana,'pedido 999 correo otra@example.com apellido: Gómez');
co($wrong['verified']===false&&$missing['verified']===false,'both denied');
co($wrong['text']===$missing['text'],'denial does not reveal whether the order exists');
foreach(['en procesamiento','processing','TRK-9','45.900'] as $private)co(!str_contains($wrong['text'],$private),'denial withholds '.$private);

// Verified: phone on file plus the purchase email.
$result=$lookup->answer(9,$ana,'pedido 9 correo cliente@example.com');
co($result['verified']===true,'phone plus email verifies');
co(str_contains($result['text'],'en procesamiento')&&str_contains($result['text'],'TRK-9')&&str_contains($result['text'],'$45.900'),'verified facts rendered');
co(str_contains($result['text'],'no confirma despacho ni entrega')&&str_contains($result['text'],'no confirma que el dinero haya sido recibido'),'verified identity does not imply verified payment or delivery');
co(!str_contains($result['text'],'cliente@example.com')&&!str_contains($result['text'],'573001112233'),'claims and phone are not echoed');

// Repeated failures lock the contact; the lock expires with its window.
for($i=0;$i<IdentityVerifier::MAX_FAILURES;$i++)$lookup->answer(9,$ana,'pedido 9 correo x@y.co apellido: Nope');
$locked=$lookup->answer(9,$ana,'pedido 9 correo cliente@example.com apellido: Pérez');
co($locked['verified']===false&&$locked['reason']==='too_many_attempts'&&str_contains($locked['text'],'15 minutos'),'rate limited after repeated failures');
co(!str_contains($locked['text'],'processing')&&!str_contains($locked['text'],'en procesamiento')&&!str_contains($locked['text'],'TRK-9'),'locked response reveals nothing');
$clock->advance(IdentityVerifier::LOCK_SECONDS+1);
co($lookup->answer(9,$ana,'pedido 9 correo cliente@example.com apellido: Pérez')['verified']===true,'lock expires');

// Agent integration: explicit reference + contact context; no context means no lookup.
$agent=new CommerceAgent(new IntentEngine(),
    new CatalogResponder(new EmptyCatalog(),new GroundedRecommender($cfg)),
    new FaqResponder([]),new RuleBasedAgent(),$lookup);
$answer=$agent->answer(['contact'=>$ana],'pedido 9 correo cliente@example.com',[]);
co(($answer['tool']??'')==='order'&&($answer['verified']??false)===true,'agent performs the verified lookup');
$answer=$agent->answer([], 'pedido 9 correo cliente@example.com', []);
co(($answer['tool']??'')==='order'&&($answer['verified']??true)===false&&str_contains($answer['text'],'canal'),'no contact context fails closed');
$answer=$agent->answer(['contact'=>$ana],'estado de mi pedido',[]);
co(($answer['tool']??'')==='order'&&str_contains($answer['text'],'número de pedido'),'missing reference asks for it');
$answer=$agent->answer(['contact'=>$ana],'reclamo del pedido 9',[]);
co(($answer['verified']??false)===false&&!str_contains($answer['text'],'processing')&&!str_contains($answer['text'],'en procesamiento'),'complaints do not reveal order data');
$noOrders=new CommerceAgent(new IntentEngine(),
    new CatalogResponder(new EmptyCatalog(),new GroundedRecommender($cfg)),
    new FaqResponder([]),new RuleBasedAgent());
co(($noOrders->answer(['contact'=>$ana],'pedido 9 correo cliente@example.com',[])['verified']??null)===null,'lookup is optional');

echo "BCC order lookup: OK\n";
