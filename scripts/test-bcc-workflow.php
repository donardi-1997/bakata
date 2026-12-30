<?php
declare(strict_types=1);
// WhatsApp automations: graph rules, storage, triggers, steps, waits and safety, on an in-memory database.
$d=__DIR__.'/../wp-content/plugins/bakata-core/';
preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',(string)file_get_contents($d.'bakata-core.php'),$files);
foreach($files[1] as $file)require_once $d."src/WhatsApp/$file.php";
use Bakata\Core\WhatsApp\{Agent,AgentProvider,BudgetGuard,CircuitBreaker,Config,Db,Dispatcher,FixedClock,InboundProcessor,LoopGuard,Migrator,PdoDb,Policy,Privacy,Runtime,Schema,Sender,SendResult,Store,Tags,Worker,WorkflowCatalog,WorkflowEngine,WorkflowGraph,WorkflowNotifier,WorkflowStore};

function wf(bool $ok,string $label):void{if(!$ok){fwrite(STDERR,"BCC workflow: $label\n");exit(1);}}
final class FakeNotifier implements WorkflowNotifier
{
    public array $sent=[];public bool $works=true;public ?Closure $slow=null;
    public function notify(int $userId,string $subject,string $body,int $conversationId=0): bool { if($this->slow!==null)($this->slow)();if($this->works)$this->sent[]=compact('userId','subject','body','conversationId');return $this->works; }
}
final class EchoAgent implements AgentProvider
{
    public int $calls=0;
    public function answer(array $context,string $input,array $facts): array { $this->calls++;return ['text'=>'IA: '.$input]; }
}
/** Lets something happen right after the worker has picked a run, or right before it queues a message, to reproduce races and faults for real. */
final class RacingDb implements Db
{
    public ?Closure $meanwhile=null;public ?Closure $beforeQueue=null;public ?Closure $afterUndo=null;
    public function __construct(private Db $db) {}
    public function table(string $name): string { return $this->db->table($name); }
    public function driver(): string { return $this->db->driver(); }
    public function exec(string $sql,array $params=[]): int { return $this->db->exec($sql,$params); }
    public function all(string $sql,array $params=[]): array { return $this->db->all($sql,$params); }
    public function one(string $sql,array $params=[]): ?array { $row=$this->db->one($sql,$params);if($this->meanwhile!==null&&str_contains($sql,'ORDER BY resume_at')){[$act,$this->meanwhile]=[$this->meanwhile,null];$act();}return $row; }
    public ?Closure $beforeAudit=null;
    public function insert(string $table,array $row,bool $ignore=false): int { if($table==='audit'&&($row['action']??'')==='conversation.close'&&$this->beforeAudit!==null)($this->beforeAudit)();if($table==='outbox'&&$this->beforeQueue!==null)($this->beforeQueue)();return $this->db->insert($table,$row,$ignore); }
    public function update(string $table,array $set,array $where): int { return $this->db->update($table,$set,$where); }
    public function transaction(callable $fn): mixed { try{return $this->db->transaction($fn);}catch(Throwable $e){if($this->afterUndo!==null){[$act,$this->afterUndo]=[$this->afterUndo,null];$act();}throw $e;} }
}
/** Shorthand: steps as id=>[type,config], edges as 'from>to' or 'from:out>to'. */
function g(array $steps,array $edges): array
{
    $nodes=[];$i=0;
    foreach($steps as $id=>[$type,$config])$nodes[]=['id'=>$id,'type'=>$type,'x'=>80+220*$i++,'y'=>100,'config'=>$config];
    return ['version'=>1,'nodes'=>$nodes,'edges'=>array_map(static function(string $edge):array{
        [$from,$to]=explode('>',$edge);[$node,$out]=explode(':',$from.':main');
        return ['from'=>$node,'out'=>$out,'to'=>$to];
    },$edges)];
}
function env(array $settings=[],bool $kill=false): array
{
    $db=new RacingDb(PdoDb::memory());$clock=new FixedClock(strtotime('2026-12-01 15:00:00 UTC')); // Tuesday 10:00 in Bogotá
    $config=new Config($settings,static fn(string $n):?string=>$n==='HASH_KEY'?'wf-key':null,$kill);
    (new Migrator($db))->migrate();
    $store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);$notifier=new FakeNotifier();
    $flows=new WorkflowStore($store);$engine=new WorkflowEngine($store,$policy,$config,$clock,$notifier);$ai=new EchoAgent();
    $inbound=new InboundProcessor($store,$config,$policy,new Agent($ai,$config,$store),null,null,$engine);
    $worker=new Worker($store,$inbound,null,$clock,$engine);
    return compact('db','clock','config','store','policy','notifier','flows','engine','ai','inbound','worker');
}
function flow(array $e,array $graph,bool $active=true,string $name='Prueba'): int
{
    $id=$e['flows']->save(null,$name,$graph,'wp:1',1);
    if($active){$problems=$e['flows']->setActive($id,true,'wp:1');wf($problems===[],'activates: '.json_encode($problems,JSON_UNESCAPED_UNICODE));}
    return $id;
}
/** A customer writes: through the webhook inbox and one worker pass, like production. */
function says(array $e,string $text,string $who='CO.ana',string $name='Ana María Rojas'): void
{
    static $n=0;$n++;
    wf($e['inbound']->accept(['kind'=>'message','key'=>"msg:$n",'wamid'=>"wamid.$n",'bsuid'=>$who,'phone'=>null,'name'=>$name,'type'=>'text','text'=>$text,'timestamp'=>$e['clock']->now()]),'accepted');
    $run=$e['worker']->run();wf(($run['errors']??[])===[]&&$run['inbox_failed']===0,'worker pass is clean: '.json_encode($run));
}
function rows(array $e,string $table,string $where='1=1',array $args=[]): array { return $e['db']->all('SELECT * FROM '.$e['db']->table($table)." WHERE $where ORDER BY id",$args); }
function runs(array $e,int $flow): array { return $e['flows']->runs($flow); }
function sentTexts(array $e): array { return array_column(rows($e,'messages','direction=? AND author=?',['out','workflow']),'body'); }
function snapshot(array $e): array { $o=[];foreach(['contacts','conversations','messages','outbox','audit','workflows','workflow_runs','counters'] as $t)$o[$t]=$e['db']->all('SELECT * FROM '.$e['db']->table($t));return $o; }
$reply=static fn(string $text='Hola {{primer_nombre}}, ya te ayudamos.'):array=>['action.reply',['text'=>$text]];
$any=['trigger.message',[]];

// 1. The new tables arrive as an append-only migration that keeps existing data.
$db=PdoDb::memory();$migrator=new Migrator($db);$migrator->migrate();
wf(Schema::VERSION===3&&$migrator->version()===3,'schema version 3');
$db->exec('DROP TABLE '.$db->table('workflows'));$db->exec('DROP TABLE '.$db->table('workflow_runs'));
$db->insert('contacts',['bsuid'=>'CO.old','created_at'=>1,'updated_at'=>1]);
$db->exec('UPDATE '.$db->table('meta').' SET v=? WHERE k=?',['1','schema_version']);
wf($migrator->migrate()===Schema::VERSION&&$db->one('SELECT bsuid FROM '.$db->table('contacts'))['bsuid']==='CO.old'&&$db->all('SELECT * FROM '.$db->table('workflow_runs'))===[],'version 1 upgrades and keeps its data');

// 2. Graph rules.
$clean=WorkflowGraph::sanitize(['nodes'=>[['id'=>'a','type'=>'trigger.message','x'=>'12','y'=>-5,'config'=>['words'=>'  envío , demora ','evil'=>1]],['id'=>'b','type'=>'action.reply','config'=>['text'=>"Hola\x07"]],['id'=>'c','type'=>'no.such'],['id'=>'../x','type'=>'action.close'],'junk'],
    'edges'=>[['from'=>'a','out'=>'main','to'=>'b'],['from'=>'a','out'=>'main','to'=>'c'],['from'=>'b','out'=>'nope','to'=>'a'],['from'=>'b','out'=>'main','to'=>'a']]]);
wf(array_column($clean['nodes'],'id')===['a','b']&&count($clean['edges'])===1&&!isset($clean['nodes'][0]['config']['evil'])&&$clean['nodes'][0]['config']['words']==='envío, demora'&&$clean['nodes'][1]['config']['text']==='Hola','sanitize keeps only known steps, ports and settings');
$two=WorkflowGraph::sanitize(g(['a'=>$any,'b'=>$reply(),'c'=>$reply()],['a>b','a>c']));
wf(count($two['edges'])===1&&$two['edges'][0]['to']==='b','one connection per output');
$messages=static fn(array $graph):string=>implode(' | ',array_column(WorkflowGraph::problems($graph),'message'));
wf(str_contains($messages(['nodes'=>[],'edges'=>[]]),'disparador'),'a trigger is required');
wf(str_contains($messages(g(['a'=>$any,'b'=>$reply('')],['a>b'])),'Escribe el mensaje'),'missing text');
wf(str_contains($messages(g(['a'=>$any,'b'=>$reply('Hola {{apellido}}')],['a>b'])),'{{apellido}}'),'unknown variable');
wf(str_contains($messages(g(['a'=>$any,'b'=>$reply('Pedido {{pedido}}')],['a>b'])),'pedido'),'order variables need an order trigger');
wf(str_contains($messages(g(['a'=>['trigger.tag',['tag'=>'!!']],'b'=>$reply()],['a>b'])),'etiqueta'),'bad tag');
wf(str_contains($messages(g(['a'=>$any,'b'=>$reply(),'c'=>['action.close',[]]],['a>b'])),'conectado'),'an unconnected step blocks activation');
wf(str_contains($messages(g(['a'=>$any,'b'=>$reply(),'c'=>['action.tag',['operation'=>'add','tag'=>'x']]],['a>b','b>c','c>b'])),'ciclo'),'cycles are rejected');
wf(str_contains($messages(g(['a'=>$any,'b'=>['logic.wait',['amount'=>60,'unit'=>'days']],'c'=>$reply()],['a>b','b>c'])),'30 días'),'waits last 30 days at most');
wf(str_contains($messages(g(['a'=>$any,'b'=>$reply(str_repeat('a',4097))],['a>b'])),'4.096'),'texts respect Meta\'s maximum');
wf(WorkflowGraph::problems(g(['a'=>$any,'b'=>$reply()],['a>b']))===[],'a complete graph has no problems');

// 3. Saving and activating.
$e=env();$draft=$e['flows']->save(null,'  ',g(['a'=>$any],[]),'wp:1',1);
wf($e['flows']->find($draft)['name']==='Automatización sin nombre'&&$e['flows']->find($draft)['status']==='inactive','drafts are saved incomplete and inactive');
wf($e['flows']->setActive($draft,true,'wp:1')!==[]&&$e['flows']->find($draft)['status']==='inactive','an incomplete one cannot be activated');
$id=flow($e,g(['a'=>$any,'b'=>$reply()],['a>b']));
$e['flows']->save($id,'Rota',g(['a'=>$any],[]),'wp:1',1);
wf($e['flows']->find($id)['status']==='inactive'&&$e['flows']->find($id)['revision']===2,'saving a broken version turns it off');

// 4. Message trigger: words, accents, whole-word start, one run per message, and the AI stays quiet.
$e=env();$id=flow($e,g(['a'=>['trigger.message',['words'=>'envío, IVA']],'b'=>$reply()],['a>b']));
says($e,'¿Cuánto demoran los ENVIOS a Tunja?');
wf(sentTexts($e)===['Hola Ana, ya te ayudamos.'],'accent-insensitive match and first name: '.json_encode(sentTexts($e),JSON_UNESCAPED_UNICODE));
wf($e['ai']->calls===0&&rows($e,'messages','status=?',['suggested'])===[],'the AI does not answer what an automation answered');
$out=rows($e,'outbox')[0];wf($out['source']==='workflow'&&$out['purpose']==='service'&&$out['status']==='queued'&&str_starts_with($out['intent_key'],'wf:'),'the reply waits in the normal outbox');
says($e,'La cuenta está activa');
wf(count(sentTexts($e))===1&&$e['ai']->calls===1&&count(rows($e,'messages','status=?',['suggested']))===1,'"activa" does not match "IVA", and the AI answers as before');
wf(count(runs($e,$id))===1&&runs($e,$id)[0]['status']==='done','one finished run');
$conversation=rows($e,'conversations')[0];$contact=rows($e,'contacts')[0];$first=rows($e,'messages')[0];
$e['engine']->onMessage($conversation,$contact,(int)$first['id'],'envío');
wf(count(runs($e,$id))===1&&count(sentTexts($e))===1,'the same message never runs twice');

// 5. New conversation and "only the first message".
$e=env();$new=flow($e,g(['a'=>['trigger.conversation',[]],'b'=>['action.tag',['operation'=>'add','tag'=>'Nuevo Cliente']]],['a>b']));$once=flow($e,g(['a'=>['trigger.message',['first_only'=>true]],'b'=>['action.tag',['operation'=>'add','tag'=>'primero']]],['a>b']));
says($e,'hola');says($e,'sigo aquí');
wf(count(runs($e,$new))===1&&count(runs($e,$once))===1,'both fire once per conversation');
$tags=Tags::normalize((string)rows($e,'contacts')[0]['tags']);sort($tags);wf($tags===['nuevo-cliente','primero'],'tags are normalized and added');

// 6. Conditions.
$branch=static function(array $settings,array $condition,string $text='hola',?callable $prepare=null):string{
    $e=env($settings);$id=flow($e,g(['a'=>['trigger.message',[]],'c'=>['logic.if',$condition],'y'=>['action.tag',['operation'=>'add','tag'=>'si']],'n'=>['action.tag',['operation'=>'add','tag'=>'no']]],['a>c','c:yes>y','c:no>n']));
    if($prepare)$prepare($e);says($e,$text);
    return (string)(Tags::normalize((string)rows($e,'contacts')[0]['tags'])[0]??'');
};
wf($branch([],['check'=>'text_contains','value'=>'garantía'],'Tengo una GARANTIA')==='si'&&$branch([],['check'=>'text_contains','value'=>'garantía'],'hola')==='no','text condition');
wf($branch([],['check'=>'within_hours'])==='si'&&$branch(['attention_start'=>'12:00'],['check'=>'within_hours'])==='no','attention hours condition');
wf($branch([],['check'=>'window_open'])==='si','24 h window condition');
wf($branch([],['check'=>'mode_is','value'=>'ai'])==='si'&&$branch([],['check'=>'mode_is','value'=>'human'])==='no','who attends condition');
wf($branch([],['check'=>'is_new'])==='si','new customer condition');
wf($branch([],['check'=>'has_tag','value'=>'vip'],'hola',static function(array $e):void{$c=$e['store']->contact('CO.ana',null);$e['db']->update('contacts',['tags'=>'vip'],['id'=>(int)$c['id']]);})==='vip','tag condition reads the contact');

// 7. Waits: resume on time, cancel when the customer writes, survive a crash without repeating the message.
$follow=g(['a'=>$any,'w'=>['logic.wait',['amount'=>2,'unit'=>'hours','stop_on_reply'=>true]],'b'=>$reply('¿Pudiste revisar la información?')],['a>w','w>b']);
$e=env();$id=flow($e,$follow);says($e,'cotización');
wf(runs($e,$id)[0]['status']==='waiting'&&sentTexts($e)===[]&&$e['ai']->calls===1,'waiting does not count as an answer');
$e['clock']->advance(3600);$e['worker']->run();wf(sentTexts($e)===[],'not before its time');
$e['clock']->advance(3601);$e['worker']->run();wf(count(sentTexts($e))===1&&runs($e,$id)[0]['status']==='done','resumes after the wait');
$run=rows($e,'workflow_runs')[0];$e['db']->update('workflow_runs',['status'=>'running','node'=>'b'],['id'=>(int)$run['id']]);
$e['worker']->run();wf(count(sentTexts($e))===1&&count(rows($e,'outbox','source=?',['workflow']))===1&&runs($e,$id)[0]['status']==='done','replaying a step after a crash sends nothing twice');
$e=env();$id=flow($e,$follow);says($e,'cotización');$e['clock']->advance(600);says($e,'ya la vi, gracias');
$list=runs($e,$id);wf(count($list)===2&&$list[1]['status']==='cancelled'&&end($list[1]['log'])['result']==='customer_replied'&&$list[0]['status']==='waiting','a new message cancels the pending wait');

// 8. Waiting customers: once per unanswered message, never for old chats, and not when someone answered.
$e=env();says($e,'mensaje viejo','CO.viejo','Viejo');$e['clock']->advance(7200);
$id=flow($e,g(['a'=>['trigger.waiting',['minutes'=>30]],'n'=>['action.notify',['user'=>7,'text'=>'{{nombre}} lleva media hora esperando.']],'m'=>['action.mode',['mode'=>'human','assignee'=>7]]],['a>n','n>m']));
says($e,'¿hola?');$e['clock']->advance(1700);$e['worker']->run();wf(runs($e,$id)===[],'not yet');
$e['clock']->advance(200);$e['worker']->run();$e['worker']->run();
wf(count(runs($e,$id))===1&&count($e['notifier']->sent)===1&&$e['notifier']->sent[0]['userId']===7&&str_contains($e['notifier']->sent[0]['body'],'Ana María Rojas'),'one notice for the chat that crossed the limit after activation');
$conversation=$e['db']->one('SELECT * FROM '.$e['db']->table('conversations').' WHERE id=2');wf($conversation['mode']==='human'&&(int)$conversation['assigned_to']===7,'and the chat is handed over');
$e=env();$id=flow($e,g(['a'=>['trigger.waiting',['minutes'=>30]],'c'=>['action.tag',['operation'=>'add','tag'=>'espera']]],['a>c']));
says($e,'hola');$c=rows($e,'conversations')[0];$o=$e['store']->enqueue('human:x',(int)$c['contact_id'],'service','text',['type'=>'text'],'human',null,(int)$c['id']);$e['store']->addMessage($c,'out','text','Hola','human',null,null,(int)$o['id'],'queued');
$e['clock']->advance(3600);$e['worker']->run();wf(runs($e,$id)===[],'an answered chat is not waiting');
$e['db']->update('outbox',['status'=>'failed'],['id'=>(int)$o['id']]);$e['worker']->run();wf(count(runs($e,$id))===1,'an answer that failed leaves the customer waiting');

// 9. Tags and orders. What an automation does never starts another one.
$e=env();$onTag=flow($e,g(['a'=>['trigger.tag',['tag'=>'vip']],'b'=>['action.mode',['mode'=>'human','assignee'=>0]]],['a>b']));$adds=flow($e,g(['a'=>$any,'b'=>['action.tag',['operation'=>'add','tag'=>'vip']]],['a>b']));
says($e,'hola');$e['worker']->run();wf(count(runs($e,$adds))===1&&runs($e,$onTag)===[],'a tag set by an automation starts nothing');
wf($e['engine']->onTag((int)rows($e,'contacts')[0]['id'],'vip')===1&&$e['engine']->onTag((int)rows($e,'contacts')[0]['id'],'otra')===0,'a tag set by a person does');
wf(runs($e,$onTag)[0]['status']==='queued','it waits for the worker');$e['worker']->run();wf(runs($e,$onTag)[0]['status']==='done'&&rows($e,'conversations')[0]['mode']==='human','the worker runs it');
$e=env();says($e,'hola');$contactId=(int)rows($e,'contacts')[0]['id'];
$e['store']->upsertTemplate(['name'=>'bcc_order_dispatched','language'=>'es_CO','category'=>'UTILITY','status'=>'APPROVED','purpose'=>'utility','components'=>'[]','synced_at'=>1]);
$graph=g(['a'=>['trigger.order',['status'=>'completed']],'c'=>['logic.if',['check'=>'order_total_over','value'=>'90000']],'t'=>['action.template',['template'=>'bcc_order_dispatched:es_CO','params'=>"{{pedido}}\n{{total_pedido}}"]],'x'=>['action.close',[]]],['a>c','c:yes>t','c:no>x']);$id=flow($e,$graph);
wf($e['engine']->onOrder($contactId,1042,'processing',9390000)===0&&$e['engine']->onOrder($contactId,1042,'completed',9390000)===1&&$e['engine']->onOrder($contactId,1042,'completed',9390000)===0,'one run per order and status');
$e['worker']->run();$o=rows($e,'outbox','source=?',['workflow'])[0];$payload=Store::decode($o['payload']);
wf($o['kind']==='template'&&$o['purpose']==='utility'&&(int)$o['order_id']===1042&&$payload['template']['name']==='bcc_order_dispatched'&&$payload['template']['language']['code']==='es_CO'&&array_column($payload['template']['components'][0]['parameters'],'text')===['1042','$93.900'],'the template leaves with its values: '.$o['payload']);
$e['engine']->onOrder($contactId,1043,'completed',500000);$e['worker']->run();wf(rows($e,'conversations')[0]['status']==='closed','the other branch closes the chat');
$e['db']->update('templates',['status'=>'PAUSED'],['name'=>'bcc_order_dispatched']);$e['engine']->onOrder($contactId,1044,'completed',9390000);$e['worker']->run();
$last=runs($e,$id)[0];wf($last['status']==='failed'&&end($last['log'])['result']==='template_not_approved','a template that is no longer approved stops the run');

// 10. Existing gates: opt-out, closed window, emergency switch.
$e=env();$id=flow($e,g(['a'=>$any,'b'=>$reply()],['a>b']));says($e,'hola');says($e,'STOP');
wf(count(runs($e,$id))===1,'a STOP keyword starts nothing');
$e['policy']->suppress((int)rows($e,'contacts')[0]['id'],'all');says($e,'hola otra vez');wf(count(runs($e,$id))===1,'a suppressed contact starts nothing');
$e=env();says($e,'hola');$id=flow($e,g(['a'=>['trigger.tag',['tag'=>'vip']],'b'=>$reply()],['a>b']));
$e['clock']->advance(90000);$e['engine']->onTag((int)rows($e,'contacts')[0]['id'],'vip');$e['worker']->run();
$last=runs($e,$id)[0];wf($last['status']==='failed'&&end($last['log'])['result']==='outside_service_window'&&sentTexts($e)===[],'no free text outside the 24 h window');
$e=env([],true);$e['flows']->save(null,'x',g(['a'=>$any,'b'=>$reply()],['a>b']),'wp:1');$e['flows']->setActive(1,true,'wp:1');
wf($e['engine']->onMessage(['id'=>1,'contact_id'=>1],['id'=>1],1,'hola')===false&&rows($e,'workflow_runs')===[]&&array_sum($e['engine']->tick())===0,'the emergency switch stops everything');

// 11. Two bots talking to each other: automations and the AI hand the chat to a person.
$e=env();$id=flow($e,g(['a'=>$any,'b'=>$reply('Respuesta automática')],['a>b']));
for($i=0;$i<LoopGuard::MAX+2;$i++){$e['clock']->advance(5);says($e,"robot $i");}
wf(LoopGuard::MAX===15&&count(sentTexts($e))===15&&rows($e,'conversations')[0]['mode']==='human','stops at 15 answers in ten minutes: '.count(sentTexts($e)));
wf(end(runs($e,$id)[0]['log'])['result']==='loop_stopped'||end(runs($e,$id)[1]['log'])['result']==='loop_stopped','the run says why');
$e=env(['auto_reply'=>true]);for($i=0;$i<LoopGuard::MAX+3;$i++){$e['clock']->advance(5);says($e,"robot $i");}
wf(count(rows($e,'outbox','source=?',['agent']))===15&&rows($e,'conversations')[0]['mode']==='human','auto-reply stops at 15 too');

// The hand-off lasts until a person gives the chat back, not until the ten minutes pass; closing the chat each time is no way around it.
$e=env();$id=flow($e,g(['a'=>$any,'b'=>$reply('Respuesta automática')],['a>b']));for($i=0;$i<LoopGuard::MAX+1;$i++)says($e,"robot $i");
$e['clock']->advance(3600);says($e,'robot otra vez');$chat=(int)rows($e,'conversations')[0]['id'];wf(count(sentTexts($e))===15,'an hour later the chat still belongs to a person');
$tagged=flow($e,g(['a'=>['trigger.tag',['tag'=>'vip']],'b'=>$reply('Por etiqueta')],['a>b']));$who=(int)rows($e,'contacts')[0]['id'];$e['engine']->onTag($who,'vip');$e['worker']->run();
wf(count(sentTexts($e))===15,'and nothing else automatic answers in it either');
$e['store']->setMode($chat,'human',1,'wp:1');$e['clock']->advance(5);$e['engine']->onTag($who,'vip');$e['worker']->run();wf(count(sentTexts($e))===16,'until a person takes it: then what they start themselves works again');
$e['store']->setMode($chat,'ai',null,'wp:1');says($e,'hola');wf(count(sentTexts($e))===17,'and automations return with the AI');
// An automation cannot give itself the chat back, whichever way it changes who attends.
foreach(['ai','human'] as $to){
    $e=env(['auto_reply'=>true]);flow($e,g(['a'=>$any,'m'=>['action.mode',['mode'=>$to]],'b'=>$reply('Respuesta automática')],['a>m','m>b']));for($i=0;$i<LoopGuard::MAX+1;$i++)says($e,"robot $i");
    $e['clock']->advance(3600);says($e,'robot otra vez');says($e,'y otra');wf(count(rows($e,'outbox'))===15&&rows($e,'conversations')[0]['mode']==='human',"handed over even if the automation changes the chat to $to: ".count(rows($e,'outbox')));
}
$who=(int)rows($e,'contacts')[0]['id'];$id=flow($e,g(['a'=>['trigger.tag',['tag'=>'vip']],'m'=>['action.mode',['mode'=>'ai']],'n'=>['action.notify',['user'=>1,'text'=>'x']]],['a>m','m>n']));$e['engine']->onTag($who,'vip');$e['worker']->run();
wf(count($e['notifier']->sent)===1&&rows($e,'conversations')[0]['mode']==='human','its internal steps go on, without giving the chat back');
// What the store has to say about an order is not part of the conversation between two bots.
$e['store']->upsertTemplate(['name'=>'bcc_order','language'=>'es_CO','category'=>'UTILITY','status'=>'APPROVED','purpose'=>'utility','components'=>'[]','synced_at'=>1]);flow($e,g(['a'=>['trigger.order',['status'=>'completed']],'t'=>['action.template',['template'=>'bcc_order:es_CO','params'=>'']]],['a>t']));
$before=count(rows($e,'outbox'));$e['engine']->onOrder($who,55,'completed',100);$e['worker']->run();wf(count(rows($e,'outbox'))===$before+1,'an order notice still leaves in a chat that was handed over');
// Answers that never left are not a loop.
$e=env();flow($e,g(['a'=>$any,'b'=>$reply('Respuesta automática')],['a>b']));for($i=0;$i<LoopGuard::MAX-1;$i++)says($e,"hola $i");$e['db']->exec('UPDATE '.$e['db']->table('outbox').' SET status=?',['failed']);says($e,'sigo');says($e,'y sigo');
wf(rows($e,'conversations')[0]['mode']==='ai','failed answers do not hand the chat over');
// A run that was already waiting when the chat was handed over stays quiet too.
$e=env();flow($e,g(['a'=>['trigger.message',['words'=>'cotizar']],'w'=>['logic.wait',['amount'=>30,'unit'=>'minutes','stop_on_reply'=>false]],'b'=>$reply('Seguimiento')],['a>w','w>b']));says($e,'quiero cotizar');
flow($e,g(['a'=>['trigger.message',['words'=>'robot']],'b'=>$reply('Respuesta automática')],['a>b']));for($i=0;$i<LoopGuard::MAX+1;$i++)says($e,"robot $i");
$e['clock']->advance(3600);$e['worker']->run();wf(count(sentTexts($e))===15&&!in_array('Seguimiento',sentTexts($e),true),'an old wait does not answer in a chat that was handed over');

// While a person attends, what is held back is the answer to the customer, not the internal work.
$talk=g(['a'=>$any,'b'=>$reply('Hola, soy automática'),'t'=>['action.tag',['operation'=>'add','tag'=>'escribio']]],['a>b','b>t']);
foreach(['human'=>['done','person_attending',true],'paused'=>['cancelled','chat_paused',false]] as $mode=>[$status,$why,$works]){
    $e=env();says($e,'hola');$e['store']->setMode((int)rows($e,'conversations')[0]['id'],$mode,1,'wp:1');$id=flow($e,$talk);says($e,'sigo aquí');$last=runs($e,$id)[0];
    wf(sentTexts($e)===[]&&$last['status']===$status&&in_array($why,array_column($last['log'],'result'),true)&&str_contains((string)rows($e,'contacts')[0]['tags'],'escribio')===$works,"with a chat in $mode mode: ".json_encode($last['log']));
}
$e=env();flow($e,g(['a'=>$any,'m'=>['action.mode',['mode'=>'human']],'b'=>$reply('Ya te atiende una persona')],['a>m','m>b']));says($e,'hola');wf(sentTexts($e)===['Ya te atiende una persona'],'an automation may still say that it handed the chat over');
$e=env();flow($e,g(['a'=>$any,'b'=>$reply('Respuesta automática'),'c'=>['action.close',[]]],['a>b','b>c']));for($i=0;$i<LoopGuard::MAX+3;$i++)says($e,"robot $i");
wf(count(sentTexts($e))===15,'the limit is per customer, also when every answer closes the chat: '.count(sentTexts($e)));
$e=env();flow($e,g(['a'=>['trigger.tag',['tag'=>'vip']],'b'=>$reply('Seguimiento')],['a>b']));says($e,'hola');$e['store']->setMode((int)rows($e,'conversations')[0]['id'],'paused',null,'wp:1');
$e['engine']->onTag((int)rows($e,'contacts')[0]['id'],'vip');$e['worker']->run();wf(sentTexts($e)===[],'nothing automatic leaves from a paused chat');

// 12. Edits, deletion, pause.
$e=env();$id=flow($e,$follow);says($e,'hola');$e['flows']->save($id,'Editada',g(['a'=>$any,'w'=>['logic.wait',['amount'=>2,'unit'=>'hours']],'z'=>$reply('Otro texto')],['a>w','w>z']),'wp:1');
$e['clock']->advance(7300);$e['worker']->run();$last=runs($e,$id)[0];wf($last['status']==='cancelled'&&end($last['log'])['result']==='step_removed','a step removed by an edit ends the run');
$e=env();$id=flow($e,$follow);says($e,'hola');$e['flows']->setActive($id,false,'wp:1');wf(runs($e,$id)[0]['status']==='cancelled','pausing cancels what was waiting');
$e=env();$id=flow($e,$follow);says($e,'hola');wf($e['flows']->delete($id,'wp:1')&&$e['flows']->find($id)===null&&rows($e,'workflow_runs')[0]['status']==='cancelled'&&!$e['flows']->delete($id,'wp:1'),'deleting cancels what was waiting');

// 12b. Off means off: neither an incomplete edit nor a pause at the worst moment lets a waiting message out.
$later=static fn(array $extra=[]):array=>g(['a'=>$any,'w'=>['logic.wait',['amount'=>10,'unit'=>'minutes','stop_on_reply'=>false]],'b'=>$reply('Tarde')]+$extra,['a>w','w>b']);
$e=env();$id=flow($e,$later());says($e,'hola');$e['flows']->save($id,'Rota',$later(['x'=>$reply('Suelto')]),'wp:1');
wf($e['flows']->find($id)['status']==='inactive'&&runs($e,$id)[0]['status']==='cancelled','an edit that turns it off cancels what was waiting');
$e['clock']->advance(700);$e['engine']->tick();wf(sentTexts($e)===[],'and nothing goes out later');
$e=env();$id=flow($e,$later());says($e,'hola');$e['clock']->advance(700);$e['db']->meanwhile=static function()use($e,$id):void{$e['flows']->setActive($id,false,'wp:1');$e['flows']->setActive($id,true,'wp:1');};
$e['engine']->tick();wf($e['db']->meanwhile===null&&sentTexts($e)===[]&&runs($e,$id)[0]['status']==='cancelled','a run paused while the worker was picking it says nothing');

// 12c. The worker stops halfway through a message and tries again: one answer, never the automation and the AI.
foreach(['after answering','before answering','after answering, turned off since'] as $moment){
    $e=env(['auto_reply'=>true]);$id=flow($e,g(['a'=>$any,'b'=>$reply('Una sola vez')],['a>b']));says($e,'hola');
    if($moment==='before answering'){$e['db']->exec('DELETE FROM '.$e['db']->table('outbox'));$e['db']->exec('DELETE FROM '.$e['db']->table('messages').' WHERE direction=?',['out']);$e['db']->update('workflow_runs',['status'=>'running','node'=>'b'],['workflow_id'=>$id]);}
    if($moment==='after answering, turned off since')$e['flows']->setActive($id,false,'wp:1');
    $e['db']->exec('UPDATE '.$e['db']->table('inbox').' SET status=?',['pending']);$e['worker']->run();
    wf(count(rows($e,'outbox'))===1&&sentTexts($e)===['Una sola vez']&&$e['ai']->calls===0,"a retry $moment gives one answer");
}

$e=env();$id=flow($e,g(['a'=>$any,'w'=>['logic.wait',['amount'=>10,'unit'=>'minutes','stop_on_reply'=>true]],'b'=>$reply('Seguimiento')],['a>w','w>b']));says($e,'hola');
$e['db']->exec('UPDATE '.$e['db']->table('inbox').' SET status=?',['pending']);$e['worker']->run();$e['clock']->advance(700);$e['worker']->run();wf(sentTexts($e)===['Seguimiento'],'a retried message does not cancel the wait it started');

// Going over an older message again cancels nothing that began after it; a later one still does.
$again=static function(array $e):void{$e['db']->exec('UPDATE '.$e['db']->table('inbox').' SET status=? WHERE id=(SELECT id FROM (SELECT MIN(id) id FROM '.$e['db']->table('inbox').') f)',['pending']);$e['worker']->run();};
$hold=['logic.wait',['amount'=>10,'unit'=>'minutes','stop_on_reply'=>true]];$e=env();$id=flow($e,g(['a'=>['trigger.message',['words'=>'cotizar']],'w'=>$hold,'b'=>$reply('Seguimiento')],['a>w','w>b']));says($e,'hola');$e['clock']->advance(5);says($e,'quiero cotizar');$again($e);
wf(runs($e,$id)[0]['status']==='waiting','an older message gone over again leaves the later wait alone');says($e,'¿siguen ahí?');wf(runs($e,$id)[0]['status']==='cancelled','a later one ends it');
$e=env();says($e,'hola');$e['clock']->advance(5);$id=flow($e,g(['a'=>['trigger.tag',['tag'=>'vip']],'w'=>$hold,'b'=>$reply('Seguimiento')],['a>w','w>b']));$e['engine']->onTag((int)rows($e,'contacts')[0]['id'],'vip');$e['engine']->tick();$again($e);
wf(runs($e,$id)[0]['status']==='waiting','also when the wait began with a tag');$e['clock']->advance(5);says($e,'sigo aquí');wf(runs($e,$id)[0]['status']==='cancelled','and a later message ends that one too');

// 12d. STOP also ends a wait that the customer's reply was meant to end.
$e=env();$id=flow($e,g(['a'=>$any,'w'=>['logic.wait',['amount'=>10,'unit'=>'minutes','stop_on_reply'=>true]],'c'=>['action.close',[]]],['a>w','w>c']));says($e,'hola');says($e,'STOP');$e['clock']->advance(700);$e['engine']->tick();
wf(runs($e,$id)[0]['status']==='cancelled'&&count(runs($e,$id))===1&&rows($e,'conversations')[0]['status']==='open','after STOP the waiting run neither closes the chat nor starts again');

// 12e. However many customers are waiting, every one is attended.
$e=env();$id=flow($e,g(['a'=>['trigger.waiting',['minutes'=>5]],'n'=>['action.notify',['user'=>1,'text'=>'Espera']]],['a>n']));
for($i=1;$i<=205;$i++){$c=$e['store']->contact("CO.w$i",null,"Cliente $i");$e['store']->addMessage($e['store']->conversation((int)$c['id']),'in','text','hola','customer',"w$i",null,null,'received');}
$e['clock']->advance(600);$e['engine']->tick(500);$e['engine']->tick(500);wf(count($e['notifier']->sent)===205,'205 waiting customers get their notice, once: '.count($e['notifier']->sent));

// It looks again before acting, and renaming it does not leave out whoever was already waiting.
$e=env();$wait=g(['a'=>['trigger.waiting',['minutes'=>30]],'n'=>['action.notify',['user'=>1,'text'=>'Espera']]],['a>n']);$id=flow($e,$wait);
foreach(['Ana','Luis'] as $i=>$name){$c=$e['store']->contact("CO.r$i",null,$name);$chats[$i]=$e['store']->conversation((int)$c['id']);$e['store']->addMessage($chats[$i],'in','text','hola','customer',"r$i",null,null,'received');}
$e['clock']->advance(1860);$e['flows']->save($id,'Otro nombre',$wait,'wp:1');$e['engine']->tick(1);$e['store']->addMessage($chats[1],'out','text','Hola Luis','human',null,null,null,'sent');$e['engine']->tick();
wf(count($e['notifier']->sent)===1&&runs($e,$id)[0]['status']==='cancelled','one notice, and none for who was answered in between: '.count($e['notifier']->sent));

$e=env();flow($e,g(['a'=>['trigger.waiting',['minutes'=>5]],'r'=>$reply('Ya te atendemos')],['a>r']));flow($e,g(['a'=>['trigger.waiting',['minutes'=>5]],'n'=>['action.notify',['user'=>1,'text'=>'Espera']]],['a>n']));
says($e,'hola');$e['clock']->advance(400);$e['engine']->tick();wf(sentTexts($e)===['Ya te atendemos']&&count($e['notifier']->sent)===1,'the answer of one automation does not silence the notice of another');

$e=env();$id=flow($e,g(['a'=>['trigger.waiting',['minutes'=>5]],'t'=>['action.tag',['operation'=>'add','tag'=>'espera']],'w'=>['logic.wait',['amount'=>10,'unit'=>'minutes','stop_on_reply'=>false]],'n'=>['action.notify',['user'=>1,'text'=>'Sigue esperando']]],['a>t','t>w','w>n']));
says($e,'hola');$e['clock']->advance(400);$e['engine']->tick();$e['store']->addMessage(rows($e,'conversations')[0],'out','text','Ya te ayudo','human',null,null,null,'sent');$e['clock']->advance(700);$e['engine']->tick();
wf($e['notifier']->sent===[]&&runs($e,$id)[0]['status']==='cancelled','it also looks again after its own waits');

// If the customer writes again before the turn comes, the wait starts over with the new message.
$e=env();$id=flow($e,$wait);foreach(['Ana','Luis'] as $i=>$name){$c=$e['store']->contact("CO.n$i",null,$name);$chats[$i]=$e['store']->conversation((int)$c['id']);$e['store']->addMessage($chats[$i],'in','text','hola','customer',"n$i",null,null,'received');}
$e['clock']->advance(1860);$e['engine']->tick(1);$e['store']->addMessage($chats[1],'in','text','otra cosa','customer','n9',null,null,'received');$e['engine']->tick();$soon=count($e['notifier']->sent);$e['clock']->advance(1860);$e['engine']->tick();
wf($soon===1&&count($e['notifier']->sent)===2,"the notice counts from the last message: $soon, ".count($e['notifier']->sent));
// Contacts who asked for silence do not take the place of the others.
$e=env();$id=flow($e,g(['a'=>['trigger.waiting',['minutes'=>5]],'n'=>['action.notify',['user'=>1,'text'=>'Espera']]],['a>n']));
for($i=1;$i<=202;$i++){$c=$e['store']->contact("CO.z$i",null,"Cliente $i");$e['store']->addMessage($e['store']->conversation((int)$c['id']),'in','text','hola','customer',"z$i",null,null,'received');if($i<202)$e['policy']->suppress((int)$c['id'],'all');}
$e['clock']->advance(600);$e['engine']->tick();wf(count($e['notifier']->sent)===1,'one waiting customer behind 201 who asked for silence is attended');

// Attended means this very message, not "around that second": one that arrives together with the notice gets its own.
$e=env();$id=flow($e,g(['a'=>['trigger.waiting',['minutes'=>5]],'n'=>['action.notify',['user'=>1,'text'=>'Espera']]],['a>n']));
$c=$e['store']->contact('CO.same',null,'Ana');$chat=$e['store']->conversation((int)$c['id']);$e['store']->addMessage($chat,'in','text','primero','customer','s1',null,null,'received');
$e['clock']->advance(600);$e['engine']->tick();$e['store']->addMessage($chat,'in','text','segundo','customer','s2',null,null,'received');$e['clock']->advance(600);$e['engine']->tick();$e['engine']->tick();
wf(count($e['notifier']->sent)===2,'a message in the same second as the previous notice also gets one: '.count($e['notifier']->sent));

// 12f. Whoever asked not to be contacted starts nothing, whatever the event.
$e=env();says($e,'hola');$who=(int)rows($e,'contacts')[0]['id'];flow($e,g(['a'=>['trigger.tag',['tag'=>'vip']],'n'=>['action.notify',['user'=>1,'text'=>'x']]],['a>n']));flow($e,g(['a'=>['trigger.order',['status'=>'completed']],'n'=>['action.notify',['user'=>1,'text'=>'x']]],['a>n']));
$e['policy']->suppress($who,'all');wf($e['engine']->onTag($who,'vip')===0&&$e['engine']->onOrder($who,7,'completed',100)===0,'a suppressed contact starts nothing from a tag or an order');

// 12g. A fault in the automations never keeps the other messages from leaving.
$e=env();$sender=new class implements Sender{public function send(array $job,array $contact): SendResult{throw new LogicException('unused');}};
$worker=new Worker($e['store'],$e['inbound'],new Dispatcher($e['store'],$e['policy'],$e['config'],$e['clock'],$sender,new CircuitBreaker($e['store'],$e['config'],$e['clock']),new BudgetGuard($e['store'],$e['config'])),$e['clock'],$e['engine']);
$e['db']->exec('DROP TABLE '.$e['db']->table('workflow_runs'));$pass=$worker->run();$again=(new Worker($e['store'],$e['inbound'],null,$e['clock'],$e['engine']))->run();
wf($pass['outbox']!==$again['outbox']&&count($pass['errors'])===1&&str_starts_with($pass['errors'][0],'workflows:'),'the queue is attended even if the automations fail: '.json_encode($pass));

// 12g2. The worker has no media at all: received files are only ever copied by the independent media pass.
$e=env();$run=$e['worker']->run();
wf(!array_key_exists('media',$run)&&(new ReflectionClass(Worker::class))->getConstructor()->getNumberOfParameters()===6&&!defined(Worker::class.'::MEDIA_SECONDS'),'the worker pass neither takes nor reports files: '.json_encode($run));

// 12h. A passing fault gets another chance, a lasting one ends the run, and neither leaves half a message behind.
$one=g(['a'=>$any,'b'=>$reply('Una')],['a>b']);$e=env();$id=flow($e,$one);$left=1;$e['db']->beforeQueue=static function()use(&$left):void{if($left-->0)throw new RuntimeException('deadlock');};
says($e,'hola');wf(sentTexts($e)===[]&&rows($e,'outbox')===[]&&runs($e,$id)[0]['status']==='waiting','a fault undoes the step and waits');$e['clock']->advance(61);$e['worker']->run();wf(sentTexts($e)===['Una']&&runs($e,$id)[0]['status']==='done','and the next try answers once');
$e=env(['auto_reply'=>true]);flow($e,$one);$left=1;$e['db']->beforeQueue=static function()use(&$left):void{if($left-->0)throw new RuntimeException('deadlock');};says($e,'hola');$e['clock']->advance(61);$e['worker']->run();
wf(count(rows($e,'outbox'))===1&&$e['ai']->calls===0,'the AI does not answer while the automation is about to try again');
$e=env(['auto_reply'=>true]);$id=flow($e,g(['a'=>$any,'x'=>['action.close',[]]],['a>x']));$e['db']->beforeAudit=static function()use($e):void{$e['db']->beforeAudit=null;throw new RuntimeException('deadlock');};says($e,'hola');
wf(runs($e,$id)[0]['status']==='waiting'&&$e['ai']->calls===1,'but it does when that automation was not going to answer');
$e=env();$id=flow($e,$one);$e['db']->beforeQueue=static function():void{throw new RuntimeException('broken');};says($e,'hola');for($i=0;$i<4;$i++){$e['clock']->advance(61);$e['worker']->run();}
wf(runs($e,$id)[0]['status']==='failed'&&rows($e,'outbox')===[]&&count(rows($e,'audit','action=?',['workflow.error']))===3,'three faults end it');
// The erasure belongs to another connection: undoing the step does not bring the run back.
$e=env();$id=flow($e,$one);$erase=static function()use($e):void{$e['db']->beforeQueue=null;$e['db']->exec('DELETE FROM '.$e['db']->table('workflow_runs'));};$e['db']->beforeQueue=$erase;$e['db']->afterUndo=$erase;
says($e,'hola');wf(rows($e,'outbox')===[]&&sentTexts($e)===[],'a customer erased while the step was running leaves no message behind');

// 12i. Losing the turn stops between steps, a notice that could not leave does not stop the rest, and a text that grew too long is not queued.
$e=env();says($e,'hola');flow($e,g(['a'=>['trigger.tag',['tag'=>'ya']]]+array_combine(['x','y'],[['action.tag',['operation'=>'add','tag'=>'uno']],['action.tag',['operation'=>'add','tag'=>'dos']]]),['a>x','x>y']));$e['engine']->onTag((int)rows($e,'contacts')[0]['id'],'ya');
$turns=0;$e['engine']->tick(5,null,static function()use(&$turns):bool{return ++$turns<=1;});wf(rows($e,'contacts')[0]['tags']==='uno','without the lease the next step waits: '.rows($e,'contacts')[0]['tags']);$e['engine']->tick();wf(rows($e,'contacts')[0]['tags']==='uno,dos','and the next pass goes on');
// The same turn applies to what a message starts, with the worker put together as in production: the rest waits for the next pass.
$e=env();$e['notifier']->slow=static fn()=>$e['clock']->advance(3600);flow($e,g(['a'=>$any,'n'=>['action.notify',['user'=>1,'text'=>'x']],'b'=>$reply('Hola')],['a>n','n>b']));
$e['worker']=Runtime::worker($e['store'],$e['config'],$e['policy'],$e['clock'],null,$e['engine']);says($e,'hola');wf(count($e['notifier']->sent)===1&&sentTexts($e)===[]&&rows($e,'outbox')===[],'the production worker and its messages share one engine');
$e['notifier']->slow=null;$e['worker']->run();wf(sentTexts($e)===['Hola']&&count(rows($e,'outbox'))===1&&count($e['notifier']->sent)===1,'and its next pass gives the answer, without a second notice');
// And the AI does not answer for it.
$e=env(['auto_reply'=>true]);$e['notifier']->slow=static fn()=>$e['clock']->advance(3600);$id=flow($e,g(['a'=>$any,'n'=>['action.notify',['user'=>1,'text'=>'x']],'b'=>$reply('Hola')],['a>n','n>b']));says($e,'hola');
wf(sentTexts($e)===[]&&runs($e,$id)[0]['status']==='running'&&$e['ai']->calls===0,'a slow notice does not take the whole pass');$e['notifier']->slow=null;$e['worker']->run();wf(sentTexts($e)===['Hola'],'and the answer leaves in the next one');
$e=env();$e['notifier']->works=false;$id=flow($e,g(['a'=>$any,'n'=>['action.notify',['user'=>1,'text'=>'x']],'t'=>['action.tag',['operation'=>'add','tag'=>'sigue']]],['a>n','n>t']));says($e,'hola');
wf(rows($e,'contacts')[0]['tags']==='sigue'&&in_array('notice_not_sent',array_column(runs($e,$id)[0]['log'],'result'),true),'a notice that fails is recorded and the run goes on');
$e=env();$id=flow($e,g(['a'=>$any,'b'=>$reply(str_repeat('a',4085).' {{nombre}}')],['a>b']));says($e,'hola');wf(sentTexts($e)===[]&&end(runs($e,$id)[0]['log'])['result']==='text_too_long','a text that grows past the limit is not queued');

// 13. The simulation explains every step and touches nothing.
$e=env();says($e,'hola');$before=snapshot($e);
$steps=$e['engine']->simulate(g(['a'=>['trigger.message',['words'=>'precio']],'c'=>['logic.if',['check'=>'has_tag','value'=>'vip']],'w'=>['logic.wait',['amount'=>1,'unit'=>'hours']],'b'=>$reply('Hola {{primer_nombre}}, te cuento.'),'x'=>['action.close',[]]],['a>c','c:yes>w','w>b','c:no>x']),['text'=>'¿Qué precio tiene?','name'=>'Laura Méndez','tags'=>'vip']);
wf(array_column($steps,'node')===['a','c','w','b']&&$steps[1]['out']==='yes'&&str_contains($steps[2]['detail'],'1 hora')&&str_contains($steps[3]['detail'],'Hola Laura, te cuento.'),'simulated path: '.json_encode($steps,JSON_UNESCAPED_UNICODE));
$no=$e['engine']->simulate(g(['a'=>['trigger.message',['words'=>'precio']],'b'=>$reply()],['a>b']),['text'=>'buenas']);
wf(count($no)===1&&$no[0]['status']==='stop','a message that does not match stops at the trigger');
wf($e['engine']->simulate(g(['a'=>$any,'b'=>$reply('Hola {{primer_nombre}}, bienvenido. {{primer_nombre}}')],['a>b']),['text'=>'x','name'=>''])[1]['detail']==='Respondería: «Hola, bienvenido.»','an unknown name leaves clean text');
wf(snapshot($e)===$before,'the simulation changes nothing');

$order=g(['a'=>['trigger.order',['status'=>'completed']],'x'=>['action.close',[]]],['a>x']);
wf($e['engine']->simulate($order,['order_status'=>'processing'])[0]['status']==='stop'&&count($e['engine']->simulate($order,['order_status'=>'completed']))===2&&count($e['engine']->simulate($order,[]))===2,'a sample order in another state does not start');

// It also says when the answer would not leave.
$late=g(['a'=>$any,'w'=>['logic.wait',['amount'=>25,'unit'=>'hours']],'b'=>$reply('Tarde'),'t'=>['action.tag',['operation'=>'add','tag'=>'x']]],['a>w','w>b','b>t']);$steps=$e['engine']->simulate($late,['text'=>'hola']);
wf(count($steps)===3&&end($steps)['status']==='stop'&&str_contains(end($steps)['detail'],'24 horas'),'an answer after the 24 hours stops the path, as in a real run');
$steps=$e['engine']->simulate($talk,['text'=>'hola','mode'=>'human']);wf(count($steps)===3&&str_contains($steps[1]['detail'],'una persona atiende'),'with a person attending it does not answer and goes on');
$steps=$e['engine']->simulate($talk,['text'=>'hola','mode'=>'paused']);wf(end($steps)['status']==='stop','a paused chat stops it');

$steps=$e['engine']->simulate(g(['a'=>$any,'b'=>$reply('{{primer_nombre}}'),'t'=>['action.tag',['operation'=>'add','tag'=>'x']]],['a>b','b>t']),['text'=>'hola','name'=>'']);wf(count($steps)===2&&end($steps)['status']==='stop','an answer that would be empty stops the path');

// What an earlier step changes counts for the next one, as in a real run.
$branch=g(['a'=>$any,'t'=>['action.tag',['operation'=>'add','tag'=>'vip']],'m'=>['action.mode',['mode'=>'human']],'c'=>['logic.if',['check'=>'has_tag','value'=>'vip']],'d'=>['logic.if',['check'=>'mode_is','value'=>'human']],'y'=>$reply('Camino real')],['a>t','t>m','m>c','c:yes>d','d:yes>y']);
$e=env();flow($e,$branch);says($e,'hola');wf(sentTexts($e)===['Camino real']&&array_column($e['engine']->simulate($branch,['text'=>'hola']),'node')===['a','t','m','c','d','y'],'the simulation follows the same path as the worker');

// 14. Privacy: runs and audit hold no message text, erasure and retention remove them.
$e=env();$id=flow($e,g(['a'=>$any,'b'=>$reply()],['a>b']));says($e,'texto-secreto-del-cliente');
$stored=json_encode([rows($e,'workflow_runs'),rows($e,'audit')],JSON_UNESCAPED_UNICODE);
wf(!str_contains($stored,'texto-secreto')&&!str_contains($stored,'Ana')&&!str_contains($stored,'ya te ayudamos'),'no text or name in runs or audit');
$privacy=new Privacy($e['store'],$e['config']);$privacy->eraseContact((int)rows($e,'contacts')[0]['id'],'wp:1');wf(rows($e,'workflow_runs')===[],'erasing a contact deletes its runs');
says($e,'hola','CO.otro','Otro');$e['clock']->advance(100);$privacy->purge($e['clock']->now());wf(rows($e,'workflow_runs')===[],'retention removes old runs');

// 15. Recipes are ready to use once their pending choices are filled, and read as plain text.
$recipes=WorkflowCatalog::recipes();wf(count($recipes)>=4&&count(array_unique(array_column($recipes,'id')))===count($recipes),'recipes');
foreach($recipes as $recipe){
    $graph=$recipe['graph'];foreach($graph['nodes'] as &$node){if($node['type']==='action.notify')$node['config']['user']=7;if($node['type']==='action.template')$node['config']['template']='bcc_order_dispatched:es_CO';}unset($node);
    wf(WorkflowGraph::problems($graph)===[],'recipe '.$recipe['id'].': '.$messages($graph));wf(WorkflowGraph::sanitize($graph)===$graph||WorkflowGraph::sanitize($graph)['edges']===$graph['edges'],'recipe is already clean');
}
$outline=WorkflowGraph::outline(g(['a'=>['trigger.message',['words'=>'precio']],'c'=>['logic.if',['check'=>'within_hours']],'b'=>$reply('Hola'),'x'=>['action.close',[]]],['a>c','c:yes>b','c:no>x']));
wf(array_column($outline,'node')===['a','c','b','x']&&array_column($outline,'branch')===[null,null,'Sí','No']&&str_contains($outline[0]['text'],'precio')&&str_contains($outline[2]['text'],'Hola'),'outline: '.json_encode($outline,JSON_UNESCAPED_UNICODE));
foreach(WorkflowCatalog::types() as $type=>$definition){wf(isset($definition['group'],$definition['label'],$definition['icon'],$definition['outputs'],$definition['fields']),"catalog entry $type");}
wf(count(WorkflowCatalog::types())===14,'14 step types');
echo "BCC workflow checks passed.\n";
