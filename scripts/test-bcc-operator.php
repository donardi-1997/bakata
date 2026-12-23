<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Outbox.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Operator.php';
use Bakata\Core\WhatsApp\{BudgetGuard,CircuitBreaker,CloudApi,Config,Dispatcher,FakeTransport,FixedClock,HttpResponse,Migrator,Operator,PdoDb,Policy,SimulatedSender,Store,TemplateCatalog};

function op(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC operator: '.$label);}
function op_throws(callable $fn,string $class,string $label):void{
    try{$fn();}catch(Throwable $e){op($e instanceof $class,$label.' wrong exception '.get_class($e));return;}
    op(false,$label.' did not throw');
}
function op_env(array $settings=[]): array
{
    $db=PdoDb::memory();$clock=new FixedClock(1700000000);
    $config=new Config($settings+['monthly_budget_minor'=>1000000,'waba_id'=>'123456','phone_number_id'=>'999'],
        static fn(string $n):?string=>match($n){'HASH_KEY'=>'operator-key','ACCESS_TOKEN'=>'test-token',default=>null});
    (new Migrator($db))->migrate();
    $store=new Store($db,$clock,$config);
    return compact('db','clock','config','store');
}
function op_conversation(array $e,string $bsuid,string $mode,?int $inboundAgo): array
{
    $c=$e['store']->contact($bsuid,null);$conversation=$e['store']->conversation((int)$c['id']);
    if($inboundAgo!==null)$e['db']->update('contacts',['last_inbound_at'=>$e['clock']->now()-$inboundAgo],['id'=>(int)$c['id']]);
    if($mode!=='ai')$e['store']->setMode((int)$conversation['id'],$mode,null,'test');
    return $e['store']->conversationById((int)$conversation['id']);
}

// 1. Human reply: only in human mode, only inside the 24h window, validated, idempotent on double submit.
$e=op_env();
$human=op_conversation($e,'CO.human','human',600);
$row=Operator::reply($e['store'],(int)$human['id'],"  Hola, soy Laura de Bakatá  ",'wp:7');
op($row['purpose']==='service'&&$row['kind']==='text'&&$row['status']==='queued'&&$row['source']==='human','reply enqueues a service text intent');
op(Store::decode($row['payload'])['text']['body']==='Hola, soy Laura de Bakatá','body is trimmed');
$history=$e['store']->history((int)$human['id'],10);
op(count($history)===1&&$history[0]['direction']==='out'&&$history[0]['author']==='human'&&(int)$history[0]['outbox_id']===(int)$row['id'],'reply is recorded in the conversation');
$again=Operator::reply($e['store'],(int)$human['id'],"Hola, soy Laura de Bakatá",'wp:7');
op((int)$again['id']===(int)$row['id']&&count($e['store']->history((int)$human['id'],10))===1,'double submit creates neither a second intent nor a second message');
op(!str_contains((string)json_encode($e['db']->all('SELECT detail FROM '.$e['db']->table('audit'))),'Laura'),'audit never stores the message text');
$audit=$e['db']->one('SELECT actor,action FROM '.$e['db']->table('audit').' WHERE action=?',['conversation.reply']);
op($audit!==null&&$audit['actor']==='wp:7','reply is audited with the operator');
op_throws(fn()=>Operator::reply($e['store'],(int)$human['id'],'   ','wp:7'),InvalidArgumentException::class,'blank text');
op_throws(fn()=>Operator::reply($e['store'],(int)$human['id'],str_repeat('a',Operator::MAX_TEXT+1),'wp:7'),InvalidArgumentException::class,'too long');
op_throws(fn()=>Operator::reply($e['store'],999,'hola','wp:7'),InvalidArgumentException::class,'unknown conversation');
op_throws(fn()=>Operator::reply($e['store'],(int)$human['id'],"hola \xE1\xFF mundo",'wp:7'),InvalidArgumentException::class,'malformed UTF-8 is a validation error, not a fatal JsonException');
op(count($e['store']->history((int)$human['id'],10))===1,'a malformed reply leaves no trace');
$ai=op_conversation($e,'CO.ai','ai',600);
op_throws(fn()=>Operator::reply($e['store'],(int)$ai['id'],'hola','wp:7'),DomainException::class,'AI mode conversation');
$stale=op_conversation($e,'CO.stale','human',2*86400);
op_throws(fn()=>Operator::reply($e['store'],(int)$stale['id'],'hola','wp:7'),DomainException::class,'outside the 24h window');
op(count($e['store']->history((int)$stale['id'],10))===0&&$e['db']->one('SELECT COUNT(*) n FROM '.$e['db']->table('outbox').' WHERE conversation_id=?',[(int)$stale['id']])['n']==0,'rejected replies leave no trace');

// 2. The queued human reply goes out through the normal gated Dispatcher.
$policy=new Policy($e['store'],$e['config'],$e['clock']);$sender=new SimulatedSender();
$dispatcher=new Dispatcher($e['store'],$policy,$e['config'],$e['clock'],$sender,new CircuitBreaker($e['store'],$e['config'],$e['clock']),new BudgetGuard($e['store'],$e['config']));
op($dispatcher->run()['sent']===1&&$e['store']->outbox((int)$row['id'])['status']==='sent','human reply is dispatched');

// 3. Ambiguous sends are listed and can be resolved explicitly; nothing is resent unless the operator says so.
$e=op_env();$c=$e['store']->contact('CO.amb',null);
$ids=[];
foreach([1,2,3,4] as $n){
    $ids[$n]=(int)$e['store']->enqueue("amb:$n",(int)$c['id'],'utility','template',['messaging_product'=>'whatsapp','type'=>'template'],'test')['id'];
}
$e['store']->enqueue('queued:ok',(int)$c['id'],'utility','template',['messaging_product'=>'whatsapp','type'=>'template'],'test');
$e['db']->exec('UPDATE '.$e['db']->table('outbox').' SET status=? WHERE id IN (?,?,?,?)',['ambiguous',...array_values($ids)]);
$list=$e['store']->ambiguousOutbox();
op(count($list)===4&&!array_key_exists('payload',$list[0]),'ambiguous list excludes payloads');
op(Operator::resolveAmbiguous($e['store'],$ids[1],'confirmed_sent','wp:7')===true&&$e['store']->outbox($ids[1])['status']==='sent','confirmed_sent');
op(Operator::resolveAmbiguous($e['store'],$ids[2],'not_sent','wp:7')===true&&$e['store']->outbox($ids[2])['status']==='failed'&&$e['store']->outbox($ids[2])['error']==='operator_not_sent','not_sent closes as failed');
op(Operator::resolveAmbiguous($e['store'],$ids[3],'resend','wp:7')===true,'resend accepted');
$r=$e['store']->outbox($ids[3]);
op($r['status']==='queued'&&(int)$r['attempts']===0&&(int)$r['next_attempt_at']<=$e['clock']->now(),'resend requeues for immediate dispatch');
op(Operator::resolveAmbiguous($e['store'],$ids[1],'resend','wp:7')===false,'a settled row cannot be resolved again');
op(Operator::resolveAmbiguous($e['store'],$ids[4]+500,'resend','wp:7')===false,'unknown row');
op_throws(fn()=>Operator::resolveAmbiguous($e['store'],$ids[4],'delete','wp:7'),InvalidArgumentException::class,'unknown resolution');
op($e['store']->outbox($ids[4])['status']==='ambiguous','invalid resolution leaves the row untouched');
op(count($e['store']->ambiguousOutbox())===1,'only unresolved rows remain listed');
op($e['db']->one('SELECT COUNT(*) n FROM '.$e['db']->table('audit').' WHERE action=?',['outbox.resolved'])['n']==3,'each resolution is audited');

// 4. Template sync upserts: a later status change reaches an already synced template.
$e=op_env();$http=new FakeTransport();$api=new CloudApi($e['config'],$http);
$tpl=static fn(string $status,string $name='order_update')=>['id'=>'1','name'=>$name,'language'=>'es_CO','status'=>$status,'category'=>'UTILITY','components'=>[['type'=>'BODY','text'=>'Pedido {{1}}']],'quality_score'=>['score'=>'GREEN']];
$http->push(new HttpResponse(200,json_encode(['data'=>[$tpl('PENDING'),$tpl('APPROVED','shipping_update')]])));
$catalog=new TemplateCatalog($e['store'],$e['config']);
op($catalog->sync($api)===2,'first sync stores two templates');
$http->push(new HttpResponse(200,json_encode(['data'=>[$tpl('APPROVED')]])));
op($catalog->sync($api)===1,'second sync reports one template');
$rows=$e['db']->all('SELECT name,status FROM '.$e['db']->table('templates').' ORDER BY name');
op(count($rows)===2,'no duplicate rows');
op($rows[0]['name']==='order_update'&&$rows[0]['status']==='APPROVED','existing template status updated by sync');
op($rows[1]['name']==='shipping_update'&&$rows[1]['status']==='APPROVED','untouched template kept');
$e['db']->exec('UPDATE '.$e['db']->table('templates').' SET reason=? WHERE name=?',['INVALID_FORMAT','order_update']);
$http->push(new HttpResponse(200,json_encode(['data'=>[$tpl('APPROVED')]])));
$catalog->sync($api);
op($e['db']->one('SELECT reason FROM '.$e['db']->table('templates').' WHERE name=?',['order_update'])['reason']==='','stale rejection reason is cleared on resync');

// 5. A form submission token (not a time bucket) makes double submits idempotent, even across a 30 s boundary;
//    a deliberate repeat from a fresh form is a new message.
$e=op_env();$conversation=op_conversation($e,'CO.token','human',600);$id=(int)$conversation['id'];
$token=bin2hex(random_bytes(16));
$e['clock']->advance(9);
$first=Operator::reply($e['store'],$id,'Un momento por favor','wp:7',$token);
$e['clock']->advance(2); // 1 s later but in the next 30 s bucket
$second=Operator::reply($e['store'],$id,'Un momento por favor','wp:7',$token);
op((int)$first['id']===(int)$second['id']&&count($e['store']->history($id,10))===1,'same submission token across a bucket boundary creates one intent and one message');
$third=Operator::reply($e['store'],$id,'Un momento por favor','wp:7',bin2hex(random_bytes(16)));
op((int)$third['id']!==(int)$first['id']&&count($e['store']->history($id,10))===2,'a fresh form with the same text is a deliberate new message');
$bad=Operator::reply($e['store'],$id,'Otro texto','wp:7','not a token!');
op((int)$bad['id']>0,'a malformed token falls back to the bucket key instead of failing');

// 6. Template sync says when it did not run because of the kill switch.
$killed=new Config(['waba_id'=>'123456','phone_number_id'=>'123456789'],static fn(string $n):?string=>$n==='HASH_KEY'?'k':null,true);
$http=new FakeTransport();
op_throws(fn()=>(new TemplateCatalog($e['store'],$killed))->sync(new CloudApi($killed,$http)),DomainException::class,'sync under kill switch');
op($http->requests===[],'no request is made under the kill switch');

echo "BCC operator checks passed.\n";
