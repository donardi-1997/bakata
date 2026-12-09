<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Automation.php';
use Bakata\Core\WhatsApp\{Config,ContextWindow,FixedClock,Migrator,PdoDb,Store};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC context: '.$label);}

$db=PdoDb::memory();$clock=new FixedClock(1700000000);
$config=new Config([],static fn(string $n):?string=>$n==='HASH_KEY'?'context-test-key':null);
(new Migrator($db))->migrate();
$store=new Store($db,$clock,$config);
$contact=$store->contact('CO.context','573001112233','Ana');
$conversation=$store->conversation((int)$contact['id']);
$id=(int)$conversation['id'];

$window=new ContextWindow($store,400);
$empty=$window->build($id);
co($empty['messages']===[]&&$empty['omitted']===['inbound'=>0,'outbound'=>0,'types'=>[]]&&$empty['estimated_chars']===0,'empty conversation');

for($i=1;$i<=60;$i++){
    $direction=$i%2===0?'out':'in';
    $body=$i===59?'mi correo es ana@example.com y mi telefono +57 300 111 2233':($i===60?'pedido 123456789012':'mensaje '.$i);
    $store->addMessage($conversation,$direction,'text',$body,$direction==='in'?'customer':'agent',null,null,null,$direction==='in'?'received':'sent');
}

$result=$window->build($id,60);
co(count($result['messages'])>0,'keeps the newest messages');
co($result['estimated_chars']<=400,'respects the character budget');
$omitted=$result['omitted'];
co($omitted['inbound']+$omitted['outbound']+count($result['messages'])===60,'accounts for every message');
co(array_sum($omitted['types'])===$omitted['inbound']+$omitted['outbound'],'omitted type counts match');
$bodies=array_column($result['messages'],'body');
co(end($bodies)==='pedido 123456789012','newest message is kept');
co(!in_array('mensaje 1',$bodies,true),'oldest message is dropped first');
co(!str_contains(implode(' ',$bodies),'ana@example.com'),'email is redacted');
co(!str_contains(implode(' ',$bodies),'+57 300 111 2233'),'phone is redacted');
co($window->build($id,60)===$result,'deterministic output');

co(ContextWindow::redact('correo a@b.co y cel 300 111 2233')==='correo [email] y cel [phone]','standalone redaction');
co(ContextWindow::redact('pedido 123456789012')==='pedido 123456789012','order numbers are preserved');
co(ContextWindow::redact('sin datos')==='sin datos','clean text unchanged');

$small=new ContextWindow($store,1);
co($small->build($id,3)['estimated_chars']<=200,'minimum budget is clamped and enforced');
$long=$store->addMessage($conversation,'in','text',str_repeat('x',5000),'customer');
$bounded=$small->build($id,2);
co(max(array_map('mb_strlen',array_column($bounded['messages'],'body')))<=1000,'bodies are bounded');

echo "BCC context: OK\n";
