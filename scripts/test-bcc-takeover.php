<?php
declare(strict_types=1);
foreach(['Config','Meta','Store','Policy','Outbox','Commerce','Inbound'] as $file)require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/'.$file.'.php';
use Bakata\Core\WhatsApp\{Agent,AgentProvider,BudgetGuard,CircuitBreaker,Config,Dispatcher,FixedClock,InboundProcessor,Migrator,PdoDb,Policy,SimulatedSender,Store};
function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC takeover: '.$label);}
$db=PdoDb::memory();$clock=new FixedClock(1700000000);
$config=new Config(['auto_reply'=>true,'attention_window'=>'always','monthly_budget_minor'=>10000],static fn($n)=>$n==='HASH_KEY'?'fixture-only':null);
(new Migrator($db))->migrate();$store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);
$contact=$store->contact('CO.takeover',null);$conversation=$store->conversation((int)$contact['id']);$id=(int)$conversation['id'];
$provider=new class($store,$id) implements AgentProvider{
    public bool $takeover=false;
    public function __construct(private Store $store,private int $id){}
    public function answer(array $context,string $input,array $facts):array{
        if($this->takeover)$this->store->setMode($this->id,'human',7,'fixture');
        return ['text'=>'Fixture reply','tool'=>null];
    }
};
$in=new InboundProcessor($store,$config,$policy,new Agent($provider,$config,$store));
$deliver=static function(string $key)use($in,$store):void{
    $in->accept(['kind'=>'message','key'=>'msg:'.$key,'wamid'=>$key,'bsuid'=>'CO.takeover','type'=>'text','text'=>'hola']);
    foreach($store->claim('inbox') as $job)$in->processOne($job);
};
$deliver('first');
$history=$store->history($id);$draft=$history[count($history)-1];$out=(int)$draft['outbox_id'];
co($out>0&&$draft['status']==='queued','reply linked to outbox');
$store->setMode($id,'human',7,'fixture');
co($store->outbox($out)['status']==='cancelled'&&$store->history($id)[1]['status']==='cancelled','takeover cancels queued agent reply');
$store->setMode($id,'ai',null,'fixture');
$sender=new SimulatedSender();$dispatcher=new Dispatcher($store,$policy,$config,$clock,$sender,new CircuitBreaker($store,$config,$clock),new BudgetGuard($store,$config));
co($dispatcher->run()['sent']===0,'resume does not resurrect cancelled reply');
$provider->takeover=true;$deliver('second');
co(count($store->history($id))===3,'takeover during model call discards answer');
$provider->takeover=false;$store->setMode($id,'ai',null,'fixture');$deliver('third');
co($dispatcher->run()['sent']===1,'new eligible reply can send');
$history=$store->history($id);$last=$history[count($history)-1];
co($last['status']==='sent','linked history reflects dispatch');
$sent=$store->outbox((int)$last['outbox_id']);
$store->applyStatus(['wamid'=>$sent['wamid'],'status'=>'delivered','opaque'=>null,'errors'=>[]]);
$history=$store->history($id);co($history[count($history)-1]['status']==='delivered','provider receipt reflected');
echo "BCC takeover: OK\n";
