<?php
declare(strict_types=1);
// Campaigns: who receives them, what each person reads, and how they leave without making any customer wait.
$d=__DIR__.'/../wp-content/plugins/bakata-core/';$GLOBALS['options']=[];
function get_option($k,$v=false){return $GLOBALS['options'][$k]??$v;} function update_option($k,$v,$a=null){$GLOBALS['options'][$k]=$v;return true;}
// The shop does not open if the plugin asks for a file that is not there.
preg_match_all("#__DIR__ \. '(/[^']+\.php)'#",(string)file_get_contents($d.'bakata-core.php'),$all);foreach($all[1] as $x)if(!is_file($d.$x)){fwrite(STDERR,"BCC campaigns: the plugin loads a missing file: $x\n");exit(1);}
preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',(string)file_get_contents($d.'bakata-core.php'),$ff);foreach($ff[1] as $x)require_once $d."src/WhatsApp/$x.php";
use Bakata\Core\WhatsApp\{AccountLimit,BudgetGuard,CampaignTemplate,CircuitBreaker,Config,Db,Dispatcher,FixedClock,Marketing,Migrator,PdoDb,Policy,Privacy,Runtime,Sender,SendResult,Store,Worker};
function ca(bool $c,string $l):void{if(!$c){fwrite(STDERR,"BCC campaigns: $l\n");exit(1);}}
final class SpySender implements Sender
{
    public array $jobs=[];public ?\Closure $before=null;
    public function send(array $job,array $contact):SendResult{if($this->before!==null)($this->before)($job);$this->jobs[]=$job;return new SendResult('wamid.ca.'.count($this->jobs),null,null);}
    /** @return list<string> "campaign" or the source of each message, in the order they left */
    public function sources():array{return array_column($this->jobs,'source');}
}
const PROMO=[['type'=>'HEADER','format'=>'IMAGE'],['type'=>'BODY','text'=>'Hola {{1}}, hasta el {{2}} tienes {{3}} en todo para tu mascota.'],['type'=>'FOOTER','text'=>'Responde BAJA si no quieres más ofertas'],
    ['type'=>'BUTTONS','buttons'=>[['type'=>'URL','text'=>'Ver ofertas','url'=>'https://tienda.test/{{1}}'],['type'=>'COPY_CODE','example'=>'NAVIDAD20'],['type'=>'QUICK_REPLY','text'=>'Detener promociones']]]];
const FILLED=['params'=>['header:image'=>'https://tienda.test/navidad.jpg','body:1'=>'{{primer_nombre}}','body:2'=>'24 de diciembre','body:3'=>'20 %','button:0'=>'navidad','button:1'=>'NAVIDAD20'],'no_name'=>'cliente'];

/** A shop with real sending and campaigns on, and one approved template. */
function shop(array $settings=[]): array
{
    $GLOBALS['options']=[];$db=PdoDb::memory();$clock=new FixedClock(1766600000); // Wednesday, 1:13 p. m. in Bogotá
    $config=new Config($settings+['campaigns'=>true,'live_send'=>true,'phone_number_id'=>'123456789','waba_id'=>'987654321'],static fn(string $n):?string=>['HASH_KEY'=>'k','ACCESS_TOKEN'=>'t'][$n]??null);
    (new Migrator($db))->migrate();$store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);$sender=new SpySender();
    $db->insert('templates',['name'=>'navidad','language'=>'es_CO','category'=>'MARKETING','status'=>'APPROVED','purpose'=>'marketing','components'=>Store::json(PROMO),'synced_at'=>$clock->now()]);
    $marketing=new Marketing($store,$policy,$config,$clock);
    $worker=new Worker($store,Runtime::inboundProcessor($store,$config,$policy),new Dispatcher($store,$policy,$config,$clock,$sender,new CircuitBreaker($store,$config,$clock),new BudgetGuard($store,$config)),$clock,null,$marketing);
    return compact('db','clock','config','store','policy','marketing','sender','worker');
}
/** People who said yes. @return list<int> */
function people(array $e,int $n,string $tags='',int $from=0): array
{
    $ids=[];for($i=$from+1;$i<=$from+$n;$i++){$id=(int)$e['store']->contact(null,'5730'.sprintf('%08d',$i),'Persona '.$i)['id'];if($tags!=='')$e['db']->update('contacts',['tags'=>$tags],['id'=>$id]);$e['policy']->consent($id,'marketing',true,'checkout');$ids[]=$id;}
    return $ids;
}
function launch(array $e,array $more=[],?int $at=null): int { $id=$e['marketing']->createCampaign('Navidad','navidad','es_CO',$more+FILLED,7,$at);ca($e['marketing']->approve($id,7),'approved');return $id; }
function outbox(array $e): array { return $e['db']->all('SELECT * FROM '.$e['db']->table('outbox').' ORDER BY id'); }

// ---------------------------------------------------------------- What each person reads
$t=new CampaignTemplate(['components'=>Store::json(PROMO)]);
ca(array_column($t->fields(),'key')===['header:image','body:1','body:2','body:3','button:0','button:1'],'what has to be filled, in the order it is read');
ca(array_slice(array_column($t->fields(),'label'),1,3)===['Hola …, hasta','hasta el … tienes','tienes … en todo'],'each value is named by the words around it');
ca($t->read(FILLED,'Laura Méndez')===['title'=>'','image'=>'https://tienda.test/navidad.jpg','body'=>'Hola Laura, hasta el 24 de diciembre tienes 20 % en todo para tu mascota.','footer'=>'Responde BAJA si no quieres más ofertas','buttons'=>['Ver ofertas','Copiar código','Detener promociones']],'the message as the customer reads it');
ca(str_contains($t->read([],'Laura')['body'],'{{1}}'),'what is not filled yet stays visible');
$c=$t->components(FILLED,'Laura Méndez');
ca($c[0]===['type'=>'header','parameters'=>[['type'=>'image','image'=>['link'=>'https://tienda.test/navidad.jpg']]]],'image');
ca($c[1]===['type'=>'body','parameters'=>[['type'=>'text','text'=>'Laura'],['type'=>'text','text'=>'24 de diciembre'],['type'=>'text','text'=>'20 %']]],'texts, in order');
ca($c[2]===['type'=>'button','sub_type'=>'url','index'=>0,'parameters'=>[['type'=>'text','text'=>'navidad']]]&&$c[3]===['type'=>'button','sub_type'=>'copy_code','index'=>1,'parameters'=>[['type'=>'coupon_code','coupon_code'=>'NAVIDAD20']]]&&count($c)===4,'link and discount code; a quick reply needs nothing');
ca($t->components(FILLED,null)[1]['parameters'][0]['text']==='cliente'&&$t->components(['params'=>['body:1'=>"{{nombre}}\n  te\testá"]],'Ana  Ruiz')[1]['parameters'][0]['text']==='Ana Ruiz te está','without a name the chosen word, and no line breaks: Meta refuses them');
$named=new CampaignTemplate(['components'=>Store::json([['type'=>'HEADER','format'=>'TEXT','text'=>'¡{{1}}!'],['type'=>'BODY','text'=>'Hola {{first_name}}']])]);
ca($named->components(['params'=>['header:1'=>'Rebajas','body:first_name'=>'{{primer_nombre}}']],'Laura')===[['type'=>'header','parameters'=>[['type'=>'text','text'=>'Rebajas']]],['type'=>'body','parameters'=>[['type'=>'text','parameter_name'=>'first_name','text'=>'Laura']]]],'named values carry their name');
$say=static fn(array $parts):CampaignTemplate=>new CampaignTemplate(['components'=>Store::json($parts)]);
ca($t->unsupported()===''&&$say([['type'=>'BODY','text'=>'x']])->unsupported()===''&&$say([['type'=>'HEADER','format'=>'VIDEO'],['type'=>'BODY','text'=>'x']])->unsupported()!==''&&$say([['type'=>'BODY','text'=>'x'],['type'=>'CAROUSEL','cards'=>[]]])->unsupported()!==''&&$say([['type'=>'BODY','text'=>'x'],['type'=>'BUTTONS','buttons'=>[['type'=>'FLOW','text'=>'y']]]])->unsupported()!=='','what cannot be filled here is recognised');
ca($t->tellsHowToStop()&&!$say([['type'=>'BODY','text'=>'Rebajas en todo']])->tellsHowToStop()&&$say([['type'=>'BODY','text'=>'x'],['type'=>'BUTTONS','buttons'=>[['type'=>'QUICK_REPLY','text'=>'No quiero más ofertas']]]])->tellsHowToStop()&&!$say([['type'=>'BODY','text'=>'x'],['type'=>'BUTTONS','buttons'=>[['type'=>'QUICK_REPLY','text'=>'Chao']]]])->tellsHowToStop(),'a way out counts only if it works here');

// ---------------------------------------------------------------- Words that stop and words that do not sign anybody up
$e=shop();[$id]=people($e,1);$yes=fn():bool=>$e['policy']->hasConsent($id,'marketing');
foreach(['BAJA.','¡Baja!','Detener promociones','quiero darme de baja','No quiero más ofertas','STOP'] as $word){$e['policy']->consent($id,'marketing',true,'checkout');ca($e['policy']->handleInbound($id,$word)==='suppressed'&&!$yes(),"stops: $word");$e['policy']->handleInbound($id,'Suscribir.');ca($yes(),'and only the person comes back');}
$e['policy']->consent($id,'marketing',false,'test');foreach(['si quiero','Sí, quiero','sí quiero la fuente','¿Suscribir?','suscribir?'] as $word)ca($e['policy']->handleInbound($id,$word)===null&&!$yes(),"an ordinary answer is not a permission: $word");
$e['policy']->consent($id,'marketing',true,'checkout');ca($e['policy']->handleInbound($id,'no quiero la azul')===null&&$yes(),'nor a goodbye');

// ---------------------------------------------------------------- Drafts reach nobody
/** The real database, with something that happens right before one write. */
final class Interrupted implements Db
{
    public ?\Closure $before=null;public function __construct(private Db $db){}
    public function driver():string{return $this->db->driver();} public function table(string $n):string{return $this->db->table($n);} public function exec(string $q,array $p=[]):int{return $this->db->exec($q,$p);}
    public function one(string $q,array $p=[]):?array{return $this->db->one($q,$p);} public function all(string $q,array $p=[]):array{return $this->db->all($q,$p);} public function insert(string $t,array $r,bool $i=false):int{return $this->db->insert($t,$r,$i);}
    public function update(string $t,array $s,array $w):int{$run=$this->before;$this->before=null;if($run!==null)$run();return $this->db->update($t,$s,$w);} public function transaction(callable $f):mixed{return $this->db->transaction($f);}
}
$off=shop(['campaigns'=>false]);people($off,2);$id=$off['marketing']->createCampaign('  <b>Navidad</b> ','navidad','es_CO',FILLED,7);
ca($off['marketing']->find($id)['name']==='Navidad'&&$off['marketing']->find($id)['segment']['params']['body:2']==='24 de diciembre'&&!$off['marketing']->approve($id,7)&&$off['marketing']->find($id)['status']==='draft','a draft can be prepared while campaigns are off, not sent');
$e=shop();$id=$e['marketing']->createCampaign('Navidad','navidad','es_CO',FILLED,7);
ca($e['marketing']->update($id,'Reyes',['tags_any'=>['VIP','Garantía extendida'],'other'=>1]+FILLED,null)&&$e['marketing']->find($id)['name']==='Reyes'&&$e['marketing']->find($id)['segment']['tags_any']===['vip','garantia-extendida']&&!isset($e['marketing']->find($id)['segment']['other']),'a draft changes, and labels are written as in the chats');
$seen=$e['marketing']->revision($e['marketing']->find($id),$e['marketing']->template($e['marketing']->find($id)));$e['marketing']->update($id,'Reyes',['tags_any'=>['vip']]+FILLED,null);ca(!$e['marketing']->approve($id,7,$seen)&&$e['marketing']->find($id)['status']==='draft','what another person changed meanwhile is not confirmed blindly');
ca($e['marketing']->approve($id,7,$e['marketing']->revision($e['marketing']->find($id),$e['marketing']->template($e['marketing']->find($id))))&&!$e['marketing']->approve($id,7)&&!$e['marketing']->update($id,'Otra',FILLED,null)&&$e['marketing']->find($id)['name']==='Reyes','once confirmed it is sent as it was confirmed');
$slow=new Interrupted($e['db']);$late=new Marketing(new Store($slow,$e['clock'],$e['config']),$e['policy'],$e['config'],$e['clock']);$race=$e['marketing']->createCampaign('Leída','navidad','es_CO',FILLED,7);$slow->before=fn()=>$e['marketing']->approve($race,7);
ca(!$late->update($race,'Tarde',FILLED,null)&&$e['marketing']->find($race)['name']==='Leída','a save that loses against a confirmation says so');
ca(!$e['marketing']->delete($id)&&$e['marketing']->delete($e['marketing']->createCampaign('x','navidad','es_CO',[],7)),'only drafts are deleted');

// ---------------------------------------------------------------- Who receives it
$e=shop();people($e,3,'vip');people($e,2,'mayorista',3);people($e,1,'',5);$e['store']->contact(null,'573099999999','Sin permiso');
[$gone]=people($e,1,'vip',6);$e['policy']->handleInbound($gone,'BAJA');[$recent]=people($e,1,'vip',7);$e['store']->enqueue('cart:1',$recent,'marketing','template',['x'=>1],'cart_recovery');
[$erased]=people($e,1,'vip',8);$e['db']->update('contacts',['phone_hash'=>null,'bsuid'=>null,'phone_enc'=>null],['id'=>$erased]);
ca($e['marketing']->audience(FILLED)===['in'=>6,'no_permission'=>2,'tags'=>0,'recent'=>1,'silenced'=>0],'everybody with permission, except who just received another one');
ca($e['marketing']->audience(['tags_any'=>['vip']])===['in'=>3,'no_permission'=>2,'tags'=>3,'recent'=>1,'silenced'=>0]&&$e['marketing']->audience(['tags_none'=>['mayorista']])['in']===4&&$e['marketing']->audience(['tags_any'=>['vip'],'tags_none'=>['vip']])['in']===0,'some labels, or all except some');
ca($e['marketing']->audience(FILLED,$e['clock']->now()+2*86400)['in']===7,'for a later date, who received another one today is in again');
$e['policy']->suppress((int)$e['store']->contactByPhone('573000000001')['id'],'all');ca($e['marketing']->audience(['tags_any'=>['vip']])===['in'=>2,'no_permission'=>2,'tags'=>3,'recent'=>1,'silenced'=>1],'who asked for no message at all is left out');
ca($e['marketing']->permissions()===['yes'=>7,'no'=>1,'unknown'=>1,'sources'=>['checkout'=>7]],'who said yes, who left and who was never asked');

// ---------------------------------------------------------------- In rounds, each person once
$e=shop();$all=people($e,45);$id=launch($e);$first=$e['marketing']->expand($id,20);
ca($first['created']===20&&$e['marketing']->find($id)['status']==='approved'&&array_map(intval(...),array_column(outbox($e),'contact_id'))===array_slice($all,0,20),'only the places given');
$other=new Marketing($e['store'],$e['policy'],$e['config'],$e['clock']);ca($other->expand($id,20)['created']===20&&$other->expand($id,20)['created']===5&&$other->find($id)['status']==='planned'&&$other->expand($id,20)['created']===0&&count(outbox($e))===45&&count(array_unique(array_column(outbox($e),'contact_id')))===45,'another process goes on where it was, until the end, without repeating anybody');
ca($other->find($id)['stats']['queued']===45,'and counts them');$half=shop();$ids=people($half,5);ca($half['marketing']->audience(FILLED,null,$ids[1])['in']===3,'how many are left from a place');
$e['db']->update('campaigns',['status'=>'approved','stats'=>'{}'],['id'=>$id]);ca($e['marketing']->expand($id)['created']===0&&count(outbox($e))===45,'not even if the place reached is lost');
$payload=Store::decode((string)outbox($e)[0]['payload']);ca($payload['template']['name']==='navidad'&&$payload['template']['components'][1]['parameters'][0]['text']==='Persona'&&!isset($payload['biz_opaque_callback_data']),'each one with their own data, and delivery notices find the message');

// ---------------------------------------------------------------- A customer never waits behind a campaign
$e=shop();people($e,60);$client=$e['store']->contact(null,'573120000000','Cliente');$chat=$e['store']->conversation((int)$client['id']);$e['db']->update('contacts',['last_inbound_at'=>$e['clock']->now()],['id'=>(int)$client['id']]);
$answer=fn(string $k)=>$e['store']->enqueue('reply:'.$k,(int)$client['id'],'service','text',['type'=>'text','text'=>['body'=>'hola']],'operator',null,(int)$chat['id']);
$id=launch($e);$answer('1');$e['sender']->before=function(array $job) use($e,$answer):void{if(count($e['sender']->jobs)===10)$answer('2');};
$pass=$e['worker']->run();$order=$e['sender']->sources();ca(!isset($e['sender']->jobs[1]['payload']['_read']),'the copy of the text for the chat is never sent');
ca($order[0]==='operator'&&$order[11]==='operator','an answer goes first, and one written while a promotion leaves goes right after it');
ca(count($order)===62&&$pass['outbox']['sent']===62&&$pass['errors']===[]&&$e['marketing']->find($id)['status']==='planned','with time left, the pass goes on until the end');

// ---------------------------------------------------------------- What holds it, and nothing piles up meanwhile
$held=static function(array $e,string $why,string $l):void{ca($e['marketing']->hold()===$why&&$e['worker']->run()!==[]&&outbox($e)===[]&&$e['marketing']->find(1)['status']==='approved',$l);};
$e=shop();people($e,3);launch($e);$GLOBALS['options'][Config::KILL_OPTION]='0';ca($e['marketing']->hold()==='','nothing holds it');
$night=shop();people($night,3);launch($night);$night['clock']->advance(8*3600);$held($night,'hours','out of hours nobody is written');$night['clock']->advance(11*3600);
ca($night['marketing']->hold()==='hours','nor on a holiday');$night['clock']->advance(24*3600);$night['worker']->run();ca(count($night['sender']->jobs)===3,'the next working day it goes on by itself');
$dark=shop(['live_send'=>false]);people($dark,3);launch($dark);ca($dark['marketing']->hold()==='sending_off'&&$dark['marketing']->feed(20)===0&&outbox($dark)===[],'with real sending off nothing is left waiting to leave one day');
$poor=shop(['monthly_budget_minor'=>1000,'price_marketing_minor'=>300]);people($poor,5);$id=launch($poor);$poor['worker']->run();
ca(count($poor['sender']->jobs)===3&&count(outbox($poor))===3&&$poor['marketing']->hold()==='budget'&&$poor['marketing']->find($id)['status']==='approved','the monthly amount stops it without losing anybody');
$new=shop();people($new,300);$id=launch($new);AccountLimit::save('TIER_250');ca(AccountLimit::get()===250,'what Meta allows the account');$new['worker']->run();
ca(count($new['sender']->jobs)===225&&$new['marketing']->hold()==='account_limit','it leaves a tenth free for order notices');$new['clock']->advance(2*86400);$new['worker']->run();ca(count($new['sender']->jobs)===300&&$new['marketing']->find($id)['status']==='planned','and goes on when Meta allows more');
// It counts when each one left, not when it was queued; a late receipt does not count the same person again.
$old=shop();people($old,300);AccountLimit::save('TIER_250');for($i=1;$i<=50;$i++)$old['store']->enqueue('order:'.$i,(int)$old['store']->contact(null,'57312'.sprintf('%07d',$i))['id'],'utility','template',['x'=>1],'logistics');
$old['clock']->advance(2*86400);foreach([1,2,3] as $pass)$old['worker']->run();ca(count($old['sender']->jobs)===50,'notices queued two days ago leave today');$id=launch($old);$old['worker']->run();ca(count($old['sender']->jobs)===225&&$old['marketing']->hold()==='account_limit','and take places of today');
$old['clock']->advance(4*86400);$old['db']->exec('UPDATE '.$old['db']->table('outbox').' SET status=?,updated_at=?',['read',$old['clock']->now()]);$old['worker']->run();ca(count($old['sender']->jobs)===350&&$old['marketing']->find($id)['status']==='planned','days later all the places are free again');
// Order notices still waiting keep their place: they go before a promotion.
$busy=shop();people($busy,20);AccountLimit::save('TIER_250');for($i=1;$i<=225;$i++)$busy['store']->enqueue('order:'.$i,(int)$busy['store']->contact(null,'57312'.sprintf('%07d',$i))['id'],'utility','template',['x'=>1],'logistics',null,null,'retry',$busy['clock']->now()+1800);launch($busy);
ca($busy['marketing']->hold()==='account_limit'&&$busy['marketing']->feed(20)===0,'a promotion does not take the place of an order notice');
// A daily cap chosen by the operator holds the round; it does not fill the queue with what cannot leave.
$capped=shop(['daily_message_cap'=>5]);people($capped,60);launch($capped);$capped['worker']->run();ca(count($capped['sender']->jobs)===5&&count(outbox($capped))===25,'five leave and one round waits, not the whole campaign');
foreach(['TIER_2K'=>2000,'TIER_100K'=>100000,'TIER_UNLIMITED'=>0] as $tier=>$n){AccountLimit::save($tier);ca(AccountLimit::get()===$n,"limit $tier");}AccountLimit::save('');ca(AccountLimit::get()===0,'an empty answer changes nothing');
$e=shop();people($e,2);$id=launch($e);$e['db']->update('templates',['status'=>'PAUSED'],['name'=>'navidad']);$held($e,'','a template paused by Meta');ca($e['marketing']->expand($id)['blocked']==='template_not_approved'&&$e['marketing']->hold($e['marketing']->find($id))==='template','is told');
$e['db']->update('templates',['status'=>'APPROVED','components'=>Store::json([['type'=>'BODY','text'=>'Otro texto']])],['name'=>'navidad']);ca($e['marketing']->hold($e['marketing']->find($id))==='template'&&$e['marketing']->feed(20)===0,'and one whose text changed after it was confirmed does not leave');
$same=PROMO;$same[0]['example']=['header_handle'=>['https://cdn.test/otra?oe='.time()]];$e['db']->update('templates',['components'=>Store::json($same)],['name'=>'navidad']);ca($e['marketing']->hold($e['marketing']->find($id))==='','with the confirmed text it goes on: Meta gives another example link in every sync');

// ---------------------------------------------------------------- Dates, stopping and results
$e=shop();people($e,30);$id=launch($e,[],$e['clock']->now()+3600);ca($e['marketing']->feed(20)===0,'not before its time');$e['clock']->advance(3601);ca($e['marketing']->feed(20)===20,'at its time');ca($e['marketing']->feed(20)===0&&$e['marketing']->feed(25)===5,'and never more than the places left by what is already waiting');
ca($e['marketing']->stop($id,7)&&!$e['marketing']->stop($id,7)&&$e['marketing']->feed(20)===0&&$e['marketing']->results($id)['cancelled']===25,'stopped: what was waiting does not leave');$e['worker']->run();ca($e['sender']->jobs===[],'nothing left');
// Even the message that was already taken from the queue, until the moment it leaves.
foreach(['stopped'=>fn(array $e,int $id)=>$e['marketing']->stop($id,7,static fn()=>null),'expired'=>fn(array $e)=>$e['clock']->advance(545)] as $how=>$happens){
    $e=shop();people($e,5);$id=launch($e,['until'=>$e['clock']->now()+600]);$e['marketing']->feed(5);$asked=0;
    (new Dispatcher($e['store'],$e['policy'],$e['config'],$e['clock'],$e['sender'],new CircuitBreaker($e['store'],$e['config'],$e['clock']),new BudgetGuard($e['store'],$e['config'])))->run(20,null,function() use(&$asked,$happens,$e,$id):bool{if(++$asked===3)$happens($e,$id);return true;});
    ca(count($e['sender']->jobs)===1&&$e['marketing']->results($id)['cancelled']>=1&&$e['marketing']->results($id)['waiting']+$e['marketing']->results($id)['cancelled']===4,"$how with one in hand: it does not leave");
}
// One that is already on its way cannot come back: the answer to "stop" waits until it has left, so nothing leaves afterwards.
$e=shop();people($e,3);$id=launch($e);$e['marketing']->feed(3);$job=$e['store']->claim('outbox',1)[0];$waits=0;
ca($e['marketing']->stop($id,7,function() use(&$waits,$e,$job):void{if(++$waits===2)$e['store']->settle($job,['status'=>'sent','wamid'=>'w']);})&&$waits===2&&$e['marketing']->results($id)['sent']===1&&$e['marketing']->results($id)['cancelled']===2,'stopping waits for the one that is leaving');
$e=shop();people($e,30);$id=launch($e,['until'=>$e['clock']->now()+600]);$e['marketing']->feed(20);$e['clock']->advance(601);$e['worker']->run();
ca($e['sender']->jobs===[]&&$e['marketing']->find($id)['status']==='expired'&&$e['marketing']->results($id)['cancelled']===20,'after its last day a promotion does not leave');
$e=shop();$ids=people($e,6);$id=launch($e);$e['marketing']->feed(6);$set=static fn(int $i,array $v)=>$e['db']->update('outbox',$v,['id'=>(int)outbox($e)[$i]['id']]);
$set(0,['status'=>'sent','conversation_id'=>5]);$set(1,['status'=>'delivered']);$set(2,['status'=>'read']);$set(3,['status'=>'failed','error_code'=>131049,'error'=>'x']);$set(4,['status'=>'blocked','error'=>'no_consent']);
ca($e['marketing']->results($id)==['waiting'=>1,'sent'=>1,'delivered'=>1,'read'=>1,'unknown'=>0,'cancelled'=>0,'answered'=>1,'problems'=>['131049'=>1,'no_consent'=>1]],'results, with what went wrong');

// The automatic clean-up deletes old messages, never what a campaign achieved; repeating it changes nothing.
$before=$e['marketing']->results($id);$set(5,['created_at'=>$e['clock']->now()+86400]);$cut=$e['clock']->now()+3600;foreach([1,2] as $time){$e['marketing']->keep($cut);ca($e['marketing']->results($id)==$before,"kept, time $time");}
(new Privacy($e['store'],$e['config']))->purge($cut);ca(count(outbox($e))===1&&$e['marketing']->results($id)==$before,'figures outlive their messages');$e['marketing']->keep($cut+3*86400);ca($e['marketing']->results($id)==$before,'also when the rest goes');
// What is already in the queue also waits, without losing anybody, when the text changes in Meta or the amount runs out.
$e=shop(['monthly_budget_minor'=>1000,'price_marketing_minor'=>300]);people($e,3);$id=launch($e);$e['marketing']->feed(3);$run=fn():array=>(new Dispatcher($e['store'],$e['policy'],$e['config'],$e['clock'],$e['sender'],new CircuitBreaker($e['store'],$e['config'],$e['clock']),new BudgetGuard($e['store'],$e['config'])))->run();
$e['db']->update('templates',['components'=>Store::json([['type'=>'BODY','text'=>'Otro texto']])],['name'=>'navidad']);$run();ca($e['sender']->jobs===[]&&$e['marketing']->results($id)['waiting']===3,'a text that nobody confirmed does not leave from the queue either');
$e['db']->update('templates',['components'=>Store::json(PROMO)],['name'=>'navidad']);$e['store']->bump('budget:month',31*86400,500);$e['clock']->advance(3600);$run();ca(count($e['sender']->jobs)===1&&$e['marketing']->results($id)['waiting']===2&&$e['marketing']->results($id)['problems']===[],'the amount that ran out holds, it does not discard');
// Turning campaigns off holds what was already in the queue, and only that.
$e=shop();$ids=people($e,3);launch($e);$e['marketing']->feed(3);$chat=$e['store']->conversation($ids[0]);$e['db']->update('contacts',['last_inbound_at'=>$e['clock']->now()],['id'=>$ids[0]]);$e['store']->enqueue('reply:x',$ids[0],'service','text',['type'=>'text'],'operator',null,(int)$chat['id']);
$closed=new Config(['campaigns'=>false]+$e['config']->all(),static fn(string $n):?string=>['HASH_KEY'=>'k','ACCESS_TOKEN'=>'t'][$n]??null);$send=static fn(Config $c):array=>(new Dispatcher($e['store'],$e['policy'],$c,$e['clock'],$e['sender'],new CircuitBreaker($e['store'],$c,$e['clock']),new BudgetGuard($e['store'],$c)))->run();
$send($closed);ca($e['sender']->sources()===['operator']&&$e['marketing']->results(1)['waiting']===3,'campaigns off: only the answer leaves');$e['clock']->advance(3600);$send($e['config']);ca(count($e['sender']->jobs)===4,'on again: they go on');

$e=shop();people($e,60);$id=launch($e,['until'=>$e['clock']->now()+30]);$e['worker']->run();ca(outbox($e)===[],'in its last minute nothing is queued just to be cancelled');
$e['store']->enqueue('otra-clave',1,'marketing','template',['x'=>1],'campaign');ca($e['marketing']->feed(1)===0,'a message of another origin does not confuse it');

// ---------------------------------------------------------------- When somebody answers
$e=shop();[$a,$b]=people($e,2);launch($e);$e['worker']->run();$left=$e['clock']->now();$e['clock']->advance(3*3600);$phone=static fn(int $i):string=>'5730'.sprintf('%08d',$i);
$in=static function(string $kind,array $more) use($e):void{static $n=0;$e['store']->receive(['key'=>'evt.'.++$n,'kind'=>$kind]+$more);$e['worker']->run();};
$e['db']->update('contacts',['name'=>'Otro nombre'],['id'=>$a]);$e['db']->update('templates',['components'=>Store::json([['type'=>'BODY','text'=>'Texto nuevo']])],['name'=>'navidad']);
$in('message',['phone_enc'=>$e['store']->sealPhone($phone(1)),'type'=>'text','text'=>'¿todavía hay?','wamid'=>'wamid.in.1','timestamp'=>$e['clock']->now()]);
$chat=$e['store']->conversation($a);$thread=$e['db']->all('SELECT * FROM '.$e['db']->table('messages').' WHERE conversation_id=? ORDER BY id',[(int)$chat['id']]);
ca(count($thread)>=2&&$thread[0]['direction']==='out'&&$thread[0]['author']==='campaign'&&(int)$thread[0]['created_at']===$left&&str_contains((string)$thread[0]['body'],'Hola Persona, hasta el 24 de diciembre')&&$thread[1]['body']==='¿todavía hay?','the chat shows the promotion before the answer, as it was sent');
$in('message',['phone_enc'=>$e['store']->sealPhone($phone(1)),'type'=>'text','text'=>'gracias','wamid'=>'wamid.in.2','timestamp'=>$e['clock']->now()]);ca(count($e['db']->all('SELECT id FROM '.$e['db']->table('messages').' WHERE author=?',['campaign']))===1,'only once');
$e['db']->exec('ALTER TABLE '.$e['db']->table('campaigns').' RENAME TO aside');$e['db']->update('outbox',['conversation_id'=>null],['source'=>'campaign']);
$in('message',['phone_enc'=>$e['store']->sealPhone($phone(1)),'type'=>'text','text'=>'sigo aquí','wamid'=>'wamid.in.3','timestamp'=>$e['clock']->now()]);ca($e['db']->one('SELECT id FROM '.$e['db']->table('messages').' WHERE body=?',['sigo aquí'])!==null,'a fault in campaigns never loses a message');$e['db']->exec('ALTER TABLE aside RENAME TO '.$e['db']->table('campaigns'));
$in('status',['wamid'=>'wamid.ca.2','status'=>'failed','errors'=>[['code'=>131050,'title'=>'stopped']]]);ca(!$e['policy']->hasConsent($b,'marketing')&&$e['policy']->isSuppressed($e['store']->contactById($b),'marketing'),'who stopped the offers inside WhatsApp is not written again');
$e['policy']->consent($b,'marketing',true,'checkout');$e['db']->exec('DELETE FROM '.$e['db']->table('suppression'));$e['policy']->consent($b,'marketing',false,'account');$in('status',['wamid'=>'wamid.ca.2','status'=>'failed','errors'=>[['code'=>131050,'title'=>'stopped']]]);ca($e['policy']->isSuppressed($e['store']->contactById($b),'marketing'),'also if the account had already stopped them: no form signs that number up again');
echo "BCC campaigns checks passed.\n";
