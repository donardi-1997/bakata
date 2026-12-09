<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
use Bakata\Core\WhatsApp\{Config,FixedClock,IdentityVerifier,Migrator,OrderActions,OrderGateway,PdoDb,Store};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC identity: '.$label);}

final class IdentityOrderGateway implements OrderGateway
{
    /** @var array<int,array<string,mixed>> */
    public array $orders=[
        9=>['id'=>9,'status'=>'processing','paid'=>true,'total_minor'=>4590000,'currency'=>'COP','payment_method'=>'cod',
            'billing_phone'=>'573001112233','billing_email'=>'Cliente@Example.com',
            'shipping'=>['first_name'=>'Ana','last_name'=>'Pérez','address_1'=>'Calle 1 #2-3','city'=>'Bogotá','state'=>'Cundinamarca','postcode'=>'110111'],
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

$db=PdoDb::memory();$clock=new FixedClock(1700000000);
$cfg=new Config(['order_writes'=>false],static fn(string $n):?string=>$n==='HASH_KEY'?'identity-test-key':null);
(new Migrator($db))->migrate();
$store=new Store($db,$clock,$cfg);
$ana=$store->contact('CO.ana','573001112233','Ana');
$luis=$store->contact('CO.luis','573009998877','Luis');
$actions=new OrderActions(new IdentityOrderGateway(),$store,$cfg);

// The order number alone never reveals data.
$r=$actions->summaryAuthorized(9,$ana,[]);
co(!$r['ok']&&$r['reason']==='insufficient_factors'&&!isset($r['order']),'order number alone is denied');

// A single factor is not enough, even when the order exists.
// Luis has no phone on file for order 9: the matching email is his only factor.
$r=$actions->summaryAuthorized(9,$luis,['email'=>'cliente@example.com']);
co(!$r['ok']&&$r['factors']===1&&!isset($r['order']),'one factor is denied');

// Order number plus the billing email of another customer is denied.
$r=$actions->summaryAuthorized(10,$ana,['email'=>'otra@example.com']);
co(!$r['ok']&&!isset($r['order']),'foreign order email alone is denied');

// Two independent factors authorize a minimal view without private fields.
$r=$actions->summaryAuthorized(9,$ana,['email'=>'  CLIENTE@example.COM ','last_name'=>'perez']);
co($r['ok']&&$r['factors']>=2,'normalized email plus last name authorizes');
$order=$r['order']??[];
co(($order['id']??0)===9&&($order['status']??'')==='processing'&&($order['tracking']??null)==='TRK-9','authorized order facts');
foreach(['billing_phone','billing_email','address_1','first_name','last_name'] as $private)co(!array_key_exists($private,$order),'private field withheld: '.$private);
co(!str_contains(json_encode($order),'Calle 1'),'street address withheld');

// Phone from the customer file plus postcode also works, with formatting differences.
$r=$actions->summaryAuthorized(9,$ana,['postcode'=>'110-111']);
co($r['ok']&&$r['factors']>=2,'phone on file plus postcode authorizes');

// A different contact cannot use their own phone for someone else's order.
$r=$actions->summaryAuthorized(10,$ana,['email'=>'otra@example.com','last_name'=>'gomez']);
co($r['ok']===true,'known email plus last name authorizes the second order');
$r=$actions->summaryAuthorized(10,$ana,['email'=>'otra@example.com','last_name'=>'Pérez']);
co(!$r['ok'],'mixed factors from different customers do not combine');

// Length-mismatched claims fail closed without warnings.
$r=$actions->summaryAuthorized(9,$ana,['email'=>'x','last_name'=>str_repeat('y',500)]);
co(!$r['ok'],'oversized mismatched claims are denied');

// Failure counter locks after five attempts, even with valid factors.
$contact=$store->contactById((int)$ana['id']);
for($i=0;$i<IdentityVerifier::MAX_FAILURES;$i++)$actions->summaryAuthorized(9,$contact,['email'=>'wrong@example.com']);
$r=$actions->summaryAuthorized(9,$contact,['email'=>'cliente@example.com','last_name'=>'Pérez']);
co(!$r['ok']&&$r['reason']==='too_many_attempts','locked after repeated failures');
$clock->advance(IdentityVerifier::LOCK_SECONDS+1);
$r=$actions->summaryAuthorized(9,$contact,['email'=>'cliente@example.com','last_name'=>'Pérez']);
co($r['ok'],'lock expires with its window');

// A success resets accumulated failures.
$actions->summaryAuthorized(9,$contact,['email'=>'wrong@example.com']);
$actions->summaryAuthorized(9,$contact,['email'=>'cliente@example.com','last_name'=>'Pérez']);
$r=$actions->summaryAuthorized(9,$contact,['email'=>'cliente@example.com','last_name'=>'Pérez']);
co($r['ok'],'success remains available after a reset');

// Audit trail carries counts only, never claims or customer data.
$audit=$db->all('SELECT detail FROM '.$db->table('audit'));
$serialized=json_encode($audit);
foreach(['cliente@example.com','573001112233','Pérez','110111','wrong@example.com'] as $pii)co(!str_contains((string)$serialized,$pii),'audit has no PII: '.$pii);
co(str_contains((string)$serialized,'factors'),'audit records factor counts');

// Unknown orders fail closed and are not cached as verified.
$r=$actions->summaryAuthorized(999,$contact,['email'=>'cliente@example.com','last_name'=>'Pérez']);
co(!$r['ok']&&$r['reason']==='order_not_found','unknown order denied');

echo "BCC identity: OK\n";
