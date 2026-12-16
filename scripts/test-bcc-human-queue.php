<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
use Bakata\Core\WhatsApp\{Config,FixedClock,Migrator,PdoDb,Store};
function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC human queue: '.$label);}
$db=PdoDb::memory();$clock=new FixedClock(1700000000);$config=new Config([],static fn($n)=>$n==='HASH_KEY'?'queue-fixture':null);
(new Migrator($db))->migrate();$store=new Store($db,$clock,$config);
$make=static function(string $key,string $mode,?int $assignee,bool $message=true)use($store,$clock):int{
    $contact=$store->contact('CO.'.$key,null);$c=$store->conversation((int)$contact['id']);$id=(int)$c['id'];
    $store->setMode($id,$mode,$assignee,'fixture');
    if($message)$store->addMessage($c,'in','text','private fixture','customer','queue.'.$key);
    $clock->advance(60);return $id;
};
$assigned=$make('assigned','human',4);
$old=$make('old','human',null);
$new=$make('new','human',null);
$missing=$make('missing','human',null,false);
$ai=$make('ai','ai',null);$paused=$make('paused','paused',null);
$closed=$make('closed','human',null);$store->closeConversation($closed,'fixture');
$rows=$store->humanQueue();
co(array_column($rows,'id')===[$old,$new,$missing,$assigned],'only open human conversations, unassigned and oldest first');
co($rows[0]['age_seconds']===360&&$rows[2]['age_seconds']===null,'age is explicit, missing stays unknown');
co(array_keys($rows[0])===['id','assigned_to','last_inbound_at','age_seconds'],'minimum fields only');
co(count($store->humanQueue(1))===1,'bounded results');
$before=$store->humanQueue();
$store->addMessage($store->conversationById($old),'out','text','draft','agent',null,null,null,'suggested');
co($before===$store->humanQueue(),'draft does not reset inbound age');
$store->setMode($old,'ai',null,'fixture');
co(!in_array($old,array_column($store->humanQueue(),'id'),true),'resumed conversation leaves human queue');
echo "BCC human queue: OK\n";
