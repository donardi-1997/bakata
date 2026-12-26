<?php
declare(strict_types=1);
// Shipping of an order: where the guide and the stage come from, when customers are told and what they read.
$d=__DIR__.'/../wp-content/plugins/bakata-core/';
preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',(string)file_get_contents($d.'bakata-core.php'),$ff);foreach($ff[1] as $x)require_once $d."src/WhatsApp/$x.php";
use Bakata\Core\WhatsApp\{Config,FixedClock,Migrator,PdoDb,Policy,Shipping,Store,WorkflowCatalog,WorkflowEngine,WorkflowGraph,WorkflowNotifier,WorkflowStore};
function sh(bool $c,string $l):void{if(!$c){fwrite(STDERR,"BCC shipping: $l\n");exit(1);}}
final class Told implements WorkflowNotifier { public array $sent=[];public function notify(int $userId,string $subject,string $body,int $conversationId=0): bool { $this->sent[]=$body;return true; } }
/** An order of WooCommerce, as far as shipping reads it. */
final class TestOrder
{
    public int $saves=0;
    public function __construct(public array $meta=[],public string $status='processing') {}
    public function get_meta(string $key,bool $single=true): mixed { return $this->meta[$key]??''; }
    public function update_meta_data(string $key,mixed $value): void { $this->meta[$key]=$value; }
    public function save_meta_data(): void { $this->saves++; }
    public function get_status(): string { return $this->status; }
}
function env(array $settings=[],bool $kill=false): array
{
    $db=PdoDb::memory();$clock=new FixedClock(1766600000);$config=new Config($settings,static fn(string $n):?string=>$n==='HASH_KEY'?'k':null,$kill);(new Migrator($db))->migrate();
    $store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);$told=new Told();$flows=new WorkflowStore($store);$engine=new WorkflowEngine($store,$policy,$config,$clock,$told);
    $contact=(int)$store->contact(null,'573150000002','Carlos Gómez')['id'];$chat=$store->conversation($contact);$store->addMessage($chat,'in','text','hola','customer','wamid.1');$db->update('contacts',['last_inbound_at'=>$clock->now()],['id'=>$contact]);
    return compact('db','clock','config','store','policy','told','flows','engine','contact');
}
function flow(array $e,string $stage,string $text): int
{
    $id=$e['flows']->save(null,'Aviso',['version'=>1,'nodes'=>[['id'=>'a','type'=>'trigger.shipping','x'=>0,'y'=>0,'config'=>['stage'=>$stage]],['id'=>'b','type'=>'action.reply','x'=>200,'y'=>0,'config'=>['text'=>$text]]],'edges'=>[['from'=>'a','out'=>'main','to'=>'b']]],'wp:1',1);
    sh(($p=$e['flows']->setActive($id,true,'wp:1'))===[],'activates: '.json_encode($p,JSON_UNESCAPED_UNICODE));return $id;
}
/** What was left to send. @return list<string> */
function queued(array $e): array { $e['engine']->tick();return array_map(static fn(array $r):string=>(string)(Store::decode((string)$r['payload'])['text']['body']??''),$e['db']->all('SELECT payload FROM '.$e['db']->table('outbox').' ORDER BY id')); }
$ship=static fn(string $stage,array $more=[]):array=>$more+['stage'=>$stage,'guide'=>'240012345678','carrier'=>'Interrapidísimo','turn'=>1];

// ---------------------------------------------------------------- Where it comes from
sh(Shipping::of(new TestOrder())===['guide'=>'','carrier'=>'','stage'=>'','dispatched'=>false],'nothing written, nothing told');
sh(Shipping::of(new TestOrder(['shipping_guide'=>' 240012345678 ']))===['guide'=>'240012345678','carrier'=>'','stage'=>'guide','dispatched'=>true],'a guide alone is the first stage: any tool may have written it');
sh(Shipping::of(new TestOrder(['_tracking_number'=>'TRK-9']))['guide']==='TRK-9','the field of other tools');
sh(Shipping::of(new TestOrder(['shipping_guide'=>'240012345678',Shipping::STAGE=>'problem',Shipping::CARRIER=>'Interrapidísimo']))===['guide'=>'240012345678','carrier'=>'Interrapidísimo','stage'=>'problem','dispatched'=>true],'the stage that the team marked');
sh(Shipping::of(new TestOrder(['shipping_guide'=>'https://x.test/guia.pdf']))===['guide'=>'','carrier'=>'','stage'=>'','dispatched'=>true],'a link is not a number to tell');
sh(Shipping::of(new TestOrder(['shipping_guide'=>'https://x.test/guia.pdf','_tracking_number'=>'TRK-9']))['guide']==='TRK-9','nor does it hide the number of another tool');
sh(Shipping::of(new TestOrder(['shipping_guide'=>'240012345678',Shipping::STAGE=>'none']))===['guide'=>'240012345678','carrier'=>'','stage'=>'','dispatched'=>false],'the team says that it has not left, whatever else is written');
sh(Shipping::of(new TestOrder([Shipping::STAGE=>'<b>otra</b>']))['stage']==='','a stage that does not exist is none');
sh(Shipping::of(new TestOrder(['shipping_guide'=>['240012345678']]))['guide']==='','nothing strange breaks it');

// ---------------------------------------------------------------- When it is news
/** An order is saved: what is told, and remembered. @return ?string */
function saved(TestOrder $o,array $meta=[]): ?string { $o->meta=$meta+$o->meta;$n=Shipping::news($o);if($n===null)return null;Shipping::told($o,$n);return $n['tell']?$n['turn'].' '.$n['stage'].' '.$n['guide']:'quiet'; }
$o=new TestOrder();sh(saved($o)===null&&$o->saves===0,'an order without shipping is not touched');
sh(saved($o,['shipping_guide'=>'240012345678'])==='1 guide 240012345678'&&saved($o)===null&&$o->saves===1,'the guide arrives; saving the order again is not news');
$told=[];foreach(['transit','problem','transit','problem','delivered'] as $stage)$told[]=saved($o,[Shipping::STAGE=>$stage]);
sh($told===['2 transit 240012345678','3 problem 240012345678','4 transit 240012345678','5 problem 240012345678','6 delivered 240012345678'],'each change is news, also a second problem and in the same second: '.json_encode($told));
$o=new TestOrder(['shipping_guide'=>'https://x.test/guia.pdf']);sh(saved($o)===null&&saved($o,['shipping_guide'=>'240012345678'])==='1 guide 240012345678','first a link and then the number: told when there is something to tell');
sh(saved($o,['shipping_guide'=>'240099999999'])==='2 guide 240099999999','a number that was wrong is told again');
$o=new TestOrder([Shipping::STAGE=>'guide']);sh(saved($o)==='quiet'&&saved($o,['shipping_guide'=>'240012345678'])==='2 guide 240012345678','a guide without its number is not told, and then it is');
$o=new TestOrder(['shipping_guide'=>'240012345678',Shipping::STAGE=>'transit']);saved($o);sh(saved($o,[Shipping::STAGE=>'none'])==='quiet'&&saved($o)===null&&saved($o,[Shipping::STAGE=>'transit'])==='3 transit 240012345678','back to not sent: nobody is told, until it leaves again');
$o=new TestOrder(['shipping_guide'=>'240012345678']);$n=Shipping::news($o);sh($n!==null&&Shipping::news($o)===$n,'what could not be told is still news the next time, and the same one');
foreach(['completed','cancelled','refunded','failed'] as $done){
    sh(saved(new TestOrder(['shipping_guide'=>'240012345678'],$done))==='quiet'&&saved(new TestOrder([Shipping::STAGE=>'transit'],$done))==='quiet',"a finished order ($done) is not on its way");
    sh(saved(new TestOrder([Shipping::STAGE=>'returned'],$done))==='1 returned ',"but how it ended is news ($done)");
}

// ---------------------------------------------------------------- What customers are told
$text='Hola {{primer_nombre}}, tu pedido {{pedido}} ya tiene guía: {{guia}} {{transportadora}}. Total {{total_pedido}}.';
$e=env();flow($e,'guide',$text);
sh($e['engine']->onShipping($e['contact'],98,$ship('transit'),9490000)===0&&queued($e)===[],'another stage starts nothing');
sh($e['engine']->onShipping($e['contact'],98,$ship('guide'),9490000)===1&&queued($e)===['Hola Carlos, tu pedido 98 ya tiene guía: 240012345678 Interrapidísimo. Total $94.900.'],'told once, with the data of the order');
sh($e['engine']->onShipping($e['contact'],98,$ship('guide'),9490000)===0&&count(queued($e))===1,'the same news twice is told once');
sh($e['engine']->onShipping($e['contact'],98,$ship('guide',['turn'=>2]),9490000)===1&&count(queued($e))===2,'the stage again: told again');
$e=env();flow($e,'transit','Pedido {{pedido}}: {{estado_pedido}}.');$e['engine']->onShipping($e['contact'],98,$ship('transit'),9490000,'processing');$seen=$e['engine']->simulate(WorkflowGraph::sanitize(['version'=>1,'nodes'=>[['id'=>'a','type'=>'trigger.shipping','x'=>0,'y'=>0,'config'=>['stage'=>'transit']],['id'=>'b','type'=>'action.reply','x'=>200,'y'=>0,'config'=>['text'=>'Pedido {{pedido}}: {{estado_pedido}}.']]],'edges'=>[['from'=>'a','out'=>'main','to'=>'b']]]),['order_id'=>98]);
sh(queued($e)===['Pedido 98: procesando.']&&str_contains($seen[1]['detail'],'Pedido 98: procesando.'),'what the test in the editor shows is what the customer reads');
$e=env();flow($e,'transit','Pedido {{pedido}}: {{estado_pedido}}.');$e['engine']->onShipping($e['contact'],98,$ship('transit'),1,'dropi-novedad');sh(!str_contains(queued($e)[0],'dropi'),'an internal name of a state is not told');
$e=env();flow($e,'guide',$text);$e['engine']->onShipping($e['contact'],98,$ship('guide',['carrier'=>'']),9490000);
sh(queued($e)===['Hola Carlos, tu pedido 98 ya tiene guía: 240012345678. Total $94.900.'],'without the carrier the sentence stays clean');
$e=env();flow($e,'guide',$text);$o=new TestOrder(['shipping_guide'=>'https://x.test/guia.pdf']);$left=[];
foreach([[],['shipping_guide'=>'240012345678'],[]] as $meta){$o->meta=$meta+$o->meta;$n=Shipping::news($o);if($n!==null){if($n['tell'])$e['engine']->onShipping($e['contact'],98,$n,9490000,'processing');Shipping::told($o,$n);}$left[]=queued($e);}
sh($left===[[],['Hola Carlos, tu pedido 98 ya tiene guía: 240012345678. Total $94.900.'],['Hola Carlos, tu pedido 98 ya tiene guía: 240012345678. Total $94.900.']],'a link becomes a number: the customer is written once, with it: '.json_encode($left,JSON_UNESCAPED_UNICODE));
$e=env();flow($e,'problem','x');$e['policy']->suppress($e['contact'],'all');sh($e['engine']->onShipping($e['contact'],98,$ship('problem'),1)===0,'who asked not to be contacted is not');
$e=env([],true);sh($e['engine']->onShipping($e['contact'],98,$ship('problem'),1)===0,'nothing while everything is stopped');

// ---------------------------------------------------------------- The editor
$graph=static fn(string $trigger,array $config,string $text):array=>WorkflowGraph::sanitize(['version'=>1,'nodes'=>[['id'=>'a','type'=>$trigger,'x'=>0,'y'=>0,'config'=>$config],['id'=>'b','type'=>'action.reply','x'=>200,'y'=>0,'config'=>['text'=>$text]]],'edges'=>[['from'=>'a','out'=>'main','to'=>'b']]]);
foreach(['trigger.shipping'=>['stage'=>'guide'],'trigger.order'=>['status'=>'processing']] as $trigger=>$config)sh(WorkflowGraph::problems($graph($trigger,$config,$text))===[],"the data of an order can be used with $trigger");
foreach(['guia','transportadora','pedido','total_pedido'] as $token){$p=WorkflowGraph::problems($graph('trigger.message',['words'=>'hola'],'Va {{'.$token.'}}'));sh(count($p)===1&&str_contains($p[0]['message'],'{{'.$token.'}} solo tiene valor cuando el disparador es un pedido'),"$token means nothing without an order: ".json_encode($p,JSON_UNESCAPED_UNICODE));}
sh(str_contains(json_encode(WorkflowGraph::outline($graph('trigger.shipping',['stage'=>'problem'],'x')),JSON_UNESCAPED_UNICODE),'El envío: tiene una novedad'),'read as a sentence');
$steps=$e['engine']->simulate($graph('trigger.shipping',['stage'=>'guide'],$text),['name'=>'Laura Méndez','order_total'=>94900]);
sh(str_contains($steps[1]['detail'],'Hola Laura, tu pedido 1042 ya tiene guía: 240000000000 Interrapidísimo. Total $94.900.'),'the test in the editor uses sample data: '.$steps[1]['detail']);
$ready=array_filter(WorkflowCatalog::recipes(),static fn(array $r):bool=>$r['graph']['nodes'][0]['type']==='trigger.shipping');
sh(array_values(array_unique(array_map(static fn(array $r):string=>$r['graph']['nodes'][0]['config']['stage'],$ready)))===['guide','transit','office','problem','delivered','returned'],'one idea for each stage');
foreach($ready as $r)foreach(WorkflowGraph::problems($r['graph']) as $p)sh(in_array($p['field']??'',['template','user'],true),"an idea only lacks what depends on the shop ({$r['id']}): ".json_encode($p,JSON_UNESCAPED_UNICODE));
echo "BCC shipping: OK\n";
