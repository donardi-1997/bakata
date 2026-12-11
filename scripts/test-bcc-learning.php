<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Automation.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Assist.php';
use Bakata\Core\WhatsApp\{Config,ConversationAnalyzer,FixedClock,IntentEngine,LearningLoop,Migrator,PdoDb,Satisfaction,Store};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC learning: '.$label);}
function store(): array
{
    $db=PdoDb::memory();$clock=new FixedClock(1700000000);
    $config=new Config([],static fn(string $n):?string=>$n==='HASH_KEY'?'learning-key':null);
    (new Migrator($db))->migrate();
    return [new Store($db,$clock,$config),$clock];
}

[$store,$clock]=store();
$contact=$store->contact('CO.learning','573001112233','Ana');
$conversation=$store->conversation((int)$contact['id']);
for($i=0;$i<25;$i++){
    $text=$i<10?'xyz':($i<20?'no llegó mi pedido':'hola');
    $store->addMessage($conversation,'in','text',$text,'customer',null);
}
for($i=2;$i<=6;$i++){
    $other=$store->contact('CO.learning'.$i,'5730011144'.$i,'Cliente '.$i);
    $csat=new Satisfaction($store,$clock);
    $csat->request((int)$store->conversation((int)$other['id'])['id']);
    $csat->record((int)$store->conversation((int)$other['id'])['id'],'2');
}
for($i=0;$i<3;$i++)$store->audit('system','handoff.support','conversation','1',['reason'=>'complaint_delivery']);
$store->audit('system','ai.fallback','agent','rules',['reason'=>'bedrock_http_500']);

$loop=new LearningLoop($store,new ConversationAnalyzer($store,new IntentEngine()),$clock);
$document=$loop->build(0,$clock->now()+1);
co($document['schema']==='bakata-bcs-learning-proposal-v1','schema');
co($document['sample']['messages']===25&&$document['sample']['csat_responses']===5&&$document['sample']['csat_average']===2.0,'sample aggregates');
co($document['sample']['handoffs']===3&&$document['sample']['ai_fallbacks']===1,'operational aggregates');
$ids=array_column($document['proposals'],'id');
sort($ids);
co($ids===['ai_fallback_review','complaint_review','csat_review','faq_gap','handoff_review'],'all review proposals: '.implode(',',$ids));
co($document['auto_applied']===false&&$document['requires_review']===true&&$document['insufficient_data']===false,'never applies changes automatically');
foreach($document['proposals'] as $proposal)co($proposal['action']==='operator_review','proposal requires an operator');
$byId=array_column($document['proposals'],null,'id');
co($byId['faq_gap']['evidence']['unknown']===10&&$byId['faq_gap']['severity']==='medium','faq gap evidence');

// Anonymized: no message bodies, contacts or identifiers.
$json=json_encode($document,JSON_UNESCAPED_UNICODE);
foreach(['xyz','no llegó mi pedido','hola','573001112233','CO.learning','Ana','Cliente 2'] as $sensitive)co(!str_contains($json,$sensitive),'no PII: '.$sensitive);

// Insufficient sample: no proposals.
$small=$loop->build(0,$clock->now()+1,100);
co($small['insufficient_data']===true&&$small['proposals']===[]&&str_contains((string)$small['note'],'insuficiente'),'insufficient sample proposes nothing');

// Healthy sample: no proposals.
[$healthy,$healthyClock]=store();
$healthyContact=$healthy->contact('CO.healthy','573001119999','Bea');
$healthyConversation=$healthy->conversation((int)$healthyContact['id']);
for($i=0;$i<25;$i++)$healthy->addMessage($healthyConversation,'in','text','hola','customer',null);
$healthyLoop=new LearningLoop($healthy,new ConversationAnalyzer($healthy,new IntentEngine()),$healthyClock);
co($healthyLoop->build(0,$healthyClock->now()+1)['proposals']===[],'healthy sample has no proposals');

// Deterministic and publishable without WordPress.
co($loop->build(0,$clock->now()+1)===$document,'deterministic');
co($loop->publish(0,$clock->now()+1)===$document,'publish returns the document without WordPress');

echo "BCC learning: OK\n";
