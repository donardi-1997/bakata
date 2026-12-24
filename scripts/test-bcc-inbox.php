<?php
declare(strict_types=1);
// Operator inbox: who is waiting, what was really sent, what is only a draft, and how it is worded.
$d=__DIR__.'/../wp-content/plugins/bakata-core/';
preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',(string)file_get_contents($d.'bakata-core.php'),$files);
foreach($files[1] as $file)require_once $d."src/WhatsApp/$file.php";
use Bakata\Core\WhatsApp\{Config,FixedClock,Inbox,Migrator,PdoDb,Presenter,Store};
function ib(bool $ok,string $label):void{if(!$ok){fwrite(STDERR,"BCC inbox: $label\n");exit(1);}}
$db=PdoDb::memory();$clock=new FixedClock(strtotime('2026-12-22 23:41:00 UTC')); // Tuesday 6:41 p. m. in Bogotá
$config=new Config([],static fn(string $n):?string=>$n==='HASH_KEY'?'ib-key':null);(new Migrator($db))->migrate();
$store=new Store($db,$clock,$config);$inbox=new Inbox($store);
$chat=static function(string $who,string $name,array $set=[]) use($store,$db):array{$c=$store->contact("CO.$who",null,$name);$v=$store->conversation((int)$c['id']);if($set)$db->update('conversations',$set,['id'=>(int)$v['id']]);return $store->conversationById((int)$v['id']);};
$in=static fn(array $v,string $text,string $type='text'):int=>$store->addMessage($v,'in',$type,$type==='text'?$text:null,'customer','wamid.'.bin2hex(random_bytes(6)));
$draft=static function(array $v,string $text,?string $sent=null) use($store,$db):string{$r=hash('sha256',$text.random_int(0,PHP_INT_MAX));$store->addMessage($v,'out','text',$text,'agent','suggested.'.$r,null,null,'suggested');
    if($sent!==null){$o=$store->enqueue('reply:'.$r,(int)$v['contact_id'],'service','text',['type'=>'text'],'agent',null,(int)$v['id']);$db->update('outbox',['status'=>$sent],['id'=>(int)$o['id']]);}return $r;};
$human=static function(array $v,string $text,string $status='queued',?string $error=null) use($store,$db):void{$o=$store->enqueue('human:'.bin2hex(random_bytes(6)),(int)$v['contact_id'],'service','text',['type'=>'text'],'human',null,(int)$v['id']);
    $db->update('outbox',['status'=>$status,'error'=>$error],['id'=>(int)$o['id']]);$store->addMessage($v,'out','text',$text,'human',null,null,(int)$o['id'],'queued');};

// Waiting and previews. Drafts, blocked and failed answers leave the customer waiting; a real one does not.
$a=$chat('a','Ana');$in($a,'¿Precio?');$draft($a,'Borrador para Ana');
$b=$chat('b','Beto');$in($b,'Hola');$draft($b,'Respuesta automática real','delivered');
$c=$chat('c','Caro',['mode'=>'human','assigned_to'=>7]);$in($c,'¿Me ayudan?');$human($c,'No salió','blocked','suppressed');
$e=$chat('d','Dora',['mode'=>'human','assigned_to'=>7]);$in($e,'Gracias');$human($e,'Con gusto','read');
$f=$chat('e','Eva');$in($f,'','image');
$z=$chat('z','Zoe');$in($z,'adiós');$store->closeConversation((int)$z['id'],'t');
$rows=[];foreach($inbox->rows([],7)['rows'] as $row)$rows[$row['name']]=$row;
ib(array_map(static fn(array $r):bool=>$r['waiting'],$rows)==['Ana'=>true,'Beto'=>false,'Caro'=>true,'Dora'=>false,'Eva'=>true],'waiting: '.json_encode(array_column($rows,'waiting','name')));
ib(!isset($rows['Zoe']),'closed chats are not listed by default');
ib($rows['Ana']['preview']['body']==='¿Precio?'&&$rows['Ana']['draft']===true,'a draft is never the preview, it is announced apart');
ib($rows['Beto']['preview']['body']==='Respuesta automática real'&&$rows['Beto']['preview']['delivery']['state']==='delivered'&&$rows['Beto']['draft']===false,'an auto-reply that really left is the preview');
ib($rows['Caro']['preview']['delivery']['state']==='blocked','the real state comes from the queue');
ib($rows['Eva']['preview']['type']==='image','messages without text keep their type');
ib($inbox->counts(7)===['all'=>5,'waiting'=>3,'unread'=>5,'mine'=>2,'ai'=>3],'counts: '.json_encode($inbox->counts(7)));
$names=static fn(array $filters,int $limit=50):array=>array_column($inbox->rows($filters,7,$limit)['rows'],'name');
ib($names(['segment'=>'waiting'])===['Eva','Caro','Ana']&&$names(['segment'=>'mine'])===['Dora','Caro']&&count($names(['segment'=>'unread']))===5,'quick filters: '.json_encode($names(['segment'=>'waiting'])));
ib($names(['q'=>'adiós'])===['Zoe']&&$names(['status'=>'closed'])===['Zoe']&&$names(['q'=>'caro'])===['Caro'],'search also finds closed chats');
ib($names(['mode'=>'human'])===['Dora','Caro']&&$names(['tag'=>'vip'])===[],'mode and tag filters');
$page=$inbox->rows([],7,2);ib(count($page['rows'])===2&&$page['more']===true&&$inbox->rows([],7,50)['more']===false,'more results are announced');

ib($page['next']!==null&&$inbox->rows([],7,50)['next']===null,'and how to ask for them');

// No limit on how many chats can be reached: page after page, each one appears once, also among chats of the same second.
$many=PdoDb::memory();(new Migrator($many))->migrate();$big=new Store($many,$clock,$config);
for($i=1;$i<=1005;$i++){$cc=$big->contact("CO.p$i",null,"Cliente $i");$vv=$big->conversation((int)$cc['id']);$many->update('conversations',['last_message_at'=>$clock->now()-intdiv($i,3)],['id'=>(int)$vv['id']]);}
$box=new Inbox($big);$seen=[];$next=null;$pages=0;do{$part=$box->rows([],7,1000,$next);array_push($seen,...array_column($part['rows'],'id'));$next=$part['next'];}while($next!==null&&++$pages<9);
ib(count($seen)===1005&&count(array_unique($seen))===1005&&$pages===1,'all 1005 chats are reached once in two pages: '.count(array_unique($seen)).' in '.($pages+1));
ib(count($box->rows([],7,50,'x-1;DROP')['rows'])===50,'a cursor that makes no sense starts from the beginning');

// The most urgent chat is the one whose 24 h window closes first.
$db->update('contacts',['last_inbound_at'=>$clock->now()-80000],['id'=>(int)$c['contact_id']]);$db->update('contacts',['last_inbound_at'=>$clock->now()-90000],['id'=>(int)$a['contact_id']]);
ib($inbox->mostUrgent()===(int)$c['id'],'most urgent chat');

// Reading clears the count without swallowing what arrives meanwhile.
$last=$in($a,'segunda');$new=$in($a,'tercera');ib((int)$store->conversationById((int)$a['id'])['unread']===3,'three unread');
$inbox->markRead((int)$a['id'],$last);ib((int)$store->conversationById((int)$a['id'])['unread']===1,'the message that arrived meanwhile stays unread');
$inbox->markRead((int)$a['id'],$new);ib((int)$store->conversationById((int)$a['id'])['unread']===0,'all read');

$inbox->markRead((int)$a['id'],$last);ib((int)$store->conversationById((int)$a['id'])['unread']===0,'a late notice from another tab does not make it unread again');

// An automatic answer belongs to the message it answered, however close the next one is; a newer draft does not hide it in the list.
$f=$chat('fast','Fabio');$in($f,'¿Precio?');$draft($f,'Cuesta 90 mil','delivered');ib(!in_array('Fabio',$names(['segment'=>'waiting']),true),'answered by the AI');
$in($f,'¿Y el envío?');ib(in_array('Fabio',$names(['segment'=>'waiting']),true),'a new message in the same second waits for its answer');
$draft($f,'El envío es gratis');$row=array_values(array_filter($inbox->rows([],7)['rows'],static fn(array $r):bool=>$r['name']==='Fabio'))[0];ib($row['preview']['body']==='¿Y el envío?'&&$row['draft']===true,'preview and draft');
$in($f,'Listo');$draft($f,'¡Gracias!','read');$draft($f,'¿Algo más?');$row=array_values(array_filter($inbox->rows([],7)['rows'],static fn(array $r):bool=>$r['name']==='Fabio'))[0];ib($row['preview']['body']==='¡Gracias!'&&$row['draft']===true,'the last answer that really left is the preview: '.$row['preview']['body']);
// Signs that mean something in SQL mean themselves in a search.
foreach(['Uno'=>'a_b','Dos'=>'axb,vip'] as $name=>$tags){$t=$chat('t'.$name,$name);$db->update('contacts',['tags'=>$tags],['id'=>(int)$t['contact_id']]);}
ib($names(['tag'=>'a_b'])===['Uno']&&$names(['q'=>'a_b'])===['Uno']&&$names(['q'=>'%'])===[],'a tag matches only itself');

// The thread resolves every state and can load older messages.
$thread=$inbox->thread((int)$a['id']);ib(array_map(static fn(array $m):?string=>$m['delivery']['state']??null,$thread['messages'])===[null,'draft',null,null]&&$thread['older']===false,'thread states');
$short=$inbox->thread((int)$a['id'],2);ib(count($short['messages'])===2&&$short['older']===true&&$short['messages'][1]['body']==='tercera','latest messages first loaded');
$older=$inbox->thread((int)$a['id'],2,(int)$short['messages'][0]['id']);ib(count($older['messages'])===2&&$older['messages'][0]['body']==='¿Precio?','older messages stay reachable');

// Words and times, in Bogotá.
$p=new Presenter($clock->now(),new DateTimeZone('America/Bogota'));$nb="\u{00A0}";$day=86400;$now=$clock->now();
ib($p->time($now)==="6:41{$nb}p.{$nb}m."&&$p->time(strtotime('2026-12-22 05:05:00 UTC'))==="12:05{$nb}a.{$nb}m.",'12 h time: '.$p->time($now));
ib($p->listTime($now)===$p->time($now)&&$p->listTime($now-$day)==='Ayer'&&$p->listTime($now-3*$day)==='Sábado'&&$p->listTime($now-40*$day)==='12/11/26','list times: '.$p->listTime($now-40*$day));
ib($p->day($now)==='Hoy'&&$p->day($now-$day)==='Ayer'&&$p->day($now-2*$day)==='Domingo, 20 de diciembre'&&$p->day(strtotime('2025-03-02 15:00:00 UTC'))==='Domingo, 2 de marzo de 2025','day separators');
ib(Presenter::duration(83000)==='23 h'&&Presenter::duration(4900)==='1 h 21 min'&&Presenter::duration(130)==='2 min'&&Presenter::duration(20)==='menos de 1 min','durations');
$w=$p->window($now-80000);ib($w['open']&&$w['tone']==='warning'&&str_contains($w['text'],'1 h 46 min'),'window about to close: '.$w['text']);
ib($p->window($now-600)['tone']==='success'&&$p->window($now-90000)['open']===false&&$p->window(null)['open']===false,'open and closed windows');
$say=static fn(string $state,?string $error=null,bool $live=true):string=>implode(' ',array_filter(array_intersect_key(Presenter::delivery(['state'=>$state,'error'=>$error,'next_attempt_at'=>0],$live),['label'=>1,'detail'=>1])));
ib($say('delivered')==='Entregado'&&$say('read')==='Leído'&&str_contains($say('blocked','suppressed'),'pidió no recibir')&&str_contains($say('failed','Some Meta text'),'Meta'),'delivery wording');
ib(str_contains($say('queued',null,false),'envío real está apagado')&&str_contains($say('queued','outside_attention_window'),'horario')&&$say('queued')==='En cola','queue wording says when nothing leaves');
ib(str_contains($say('draft'),'no enviado')&&str_contains($say('ambiguous'),'confirmar'),'drafts and unknown outcomes');
ib(!str_contains($say('failed','raw_internal_code'),'raw_internal_code')&&!str_contains($say('blocked','x_y'),'x_y'),'internal codes never reach the screen');
ib(Presenter::initials('Laura Méndez')==='LM'&&Presenter::initials('')==='?'&&Presenter::initials('ángela')==='Á','initials');
ib(Presenter::identity(['phone_last4'=>'7821'])==='•••• 7821'&&Presenter::identity(['username'=>'laura.m','phone_last4'=>null])==='@laura.m'&&Presenter::identity(['bsuid'=>'CO.123','phone_last4'=>null])==='Número oculto','masked identity');
echo "BCC inbox checks passed.\n";
