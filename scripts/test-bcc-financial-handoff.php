<?php
declare(strict_types=1);
foreach(['Config','Meta','Store','Policy','Commerce','Inbound'] as $file)require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/'.$file.'.php';
use Bakata\Core\WhatsApp\{Agent,AgentProvider,Config,FixedClock,InboundProcessor,Migrator,PdoDb,Policy,Store};
function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC financial handoff: '.$label);}
$db=PdoDb::memory();$clock=new FixedClock(1700000000);
$config=new Config(['auto_reply'=>true],static fn($n)=>$n==='HASH_KEY'?'fixture-key':null);
(new Migrator($db))->migrate();$store=new Store($db,$clock,$config);
$provider=new class implements AgentProvider{
    public int $calls=0;
    public function answer(array $context,string $input,array $facts):array{$this->calls++;return ['text'=>'Respuesta fixture','tool'=>null];}
};
$in=new InboundProcessor($store,$config,new Policy($store,$config,$clock),new Agent($provider,$config,$store));
foreach(['Quiero cancelar mi pedido 123','Anular la compra','Solicito un reembolso','Quiero devolver el producto','¿Cómo va mi devolución?','Tengo un contracargo'] as $i=>$message){
    $contact=$store->contact('CO.fixture'.$i,null);
    $conversation=$store->conversation((int)$contact['id']);
    $event=['kind'=>'message','key'=>'financial:'.$i,'wamid'=>'fixture.'.$i,'bsuid'=>'CO.fixture'.$i,'type'=>'text','text'=>$message];
    co($in->accept($event),'accepted fixture');
    foreach($store->claim('inbox',10) as $job)$in->processOne($job);
    co($store->conversationById((int)$conversation['id'])['mode']==='human','financial request routed to human');
    co(count($store->history((int)$conversation['id']))===1,'no agent draft');
}
co($provider->calls===0,'provider never receives financial requests');
co((int)$db->one('SELECT COUNT(*) n FROM '.$db->table('outbox'))['n']===0,'no automatic outgoing financial messages');
$contact=$store->contact('CO.ordinary',null);$conversation=$store->conversation((int)$contact['id']);
$in->accept(['kind'=>'message','key'=>'ordinary','wamid'=>'ordinary','bsuid'=>'CO.ordinary','type'=>'text','text'=>'¿Cuál es el precio?']);
foreach($store->claim('inbox',10) as $job)$in->processOne($job);
co($provider->calls===1&&$store->conversationById((int)$conversation['id'])['mode']==='ai','ordinary conversation remains automated');
echo "BCC financial handoff: OK\n";
