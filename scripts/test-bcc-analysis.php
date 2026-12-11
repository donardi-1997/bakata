<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Assist.php';
use Bakata\Core\WhatsApp\{Config,ConversationAnalyzer,FixedClock,IntentEngine,Migrator,PdoDb,Store};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC analysis: '.$label);}

$db=PdoDb::memory();$clock=new FixedClock(1700000000);
$config=new Config([],static fn(string $n):?string=>$n==='HASH_KEY'?'analysis-key':null);
(new Migrator($db))->migrate();
$store=new Store($db,$clock,$config);
$contact=$store->contact('CO.analysis','573001112233','Ana');
$conversation=$store->conversation((int)$contact['id']);

$store->addMessage($conversation,'in','text','hola','customer',null);
$clock->advance(10);
$store->addMessage($conversation,'in','text','no llegó mi pedido','customer',null);
$clock->advance(10);
$store->addMessage($conversation,'in','text','xyz','customer',null);
$clock->advance(10);
$store->addMessage($conversation,'out','text','respuesta del agente','agent',null);
$store->addMessage($conversation,'in','text',null,'customer',null);
$store->addMessage($conversation,'in','image',null,'customer',null);

$analyzer=new ConversationAnalyzer($store,new IntentEngine());
$result=$analyzer->analyze(0,$clock->now()+1);
co($result['messages_analyzed']===3,'only inbound text with a body is analyzed');
co(($result['intents']['greeting']??0)===1&&($result['intents']['complaint']??0)===1&&($result['intents']['unknown']??0)===1,'intent counts');
co(($result['complaints']['delivery']??0)===1,'complaint category');
co($result['unknown']===1&&$result['truncated']===false,'unknown count and no truncation');

$json=json_encode($result,JSON_UNESCAPED_UNICODE);
foreach(['hola','no llegó mi pedido','xyz','573001112233','CO.analysis','Ana'] as $sensitive)co(!str_contains($json,$sensitive),'analysis omits: '.$sensitive);

co($analyzer->analyze($clock->now()-15,$clock->now()+1)['messages_analyzed']===1,'period filters messages');
$limited=$analyzer->analyze(0,$clock->now()+1,2);
co($limited['messages_analyzed']===2&&$limited['truncated']===true,'limit is bounded and reported');
co($analyzer->analyze(0,$clock->now()+1)===$result,'analysis is deterministic');
co($analyzer->publish(0,$clock->now()+1)===$result,'publish returns the aggregate without WordPress');
try{$analyzer->analyze(10,5);co(false,'invalid period must throw');}catch(InvalidArgumentException){}

echo "BCC analysis: OK\n";
