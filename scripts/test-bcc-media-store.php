<?php
// Incoming files are copied into a private store on receipt, within limits, and removed with the chat.
declare(strict_types=1);
$d=__DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/';
preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',(string)file_get_contents($d.'../../bakata-core.php'),$files);foreach($files[1] as $f)require_once $d.$f.'.php';
use Bakata\Core\WhatsApp\{BudgetGuard,CircuitBreaker,Dispatcher,SimulatedSender,WorkflowEngine,WorkflowNotifier,WorkflowStore,CloudApi,Config,FakeTransport,FixedClock,HttpResponse,InboundProcessor,Inbox,MediaLibrary,MediaSource,MediaTooLargeException,MetaApiException,Migrator,PdoDb,Policy,Privacy,Schema,Store,TransportException,Worker,WpHttpTransport};

function ok(bool $c,string $l):void{if(!$c){fwrite(STDERR,"BCC media store: $l\n");exit(1);}}
$log=(string)tempnam(sys_get_temp_dir(),'bcc-log');ini_set('error_log',$log);register_shutdown_function(static fn()=>@unlink($log));

/** Meta as the plugin sees it: what the metadata says and what the download returns. */
final class Source implements MediaSource
{
    public int $lookups=0;public int $downloads=0;
    public ?\Throwable $fail=null;public ?string $sha=null;public ?int $declared=null;public ?\Closure $during=null;
    public function __construct(public string $bytes='bytes-1',public string $mime='image/jpeg'){}
    public function media(string $mediaId): array
    {
        $this->lookups++;if($this->fail!==null)throw $this->fail;
        return ['url'=>'https://lookaside.fbsbx.com/x?mid='.$mediaId,'mime_type'=>$this->mime,'sha256'=>$this->sha??hash('sha256',$this->bytes),'file_size'=>$this->declared??strlen($this->bytes)];
    }
    public function download(array $media): string{$this->downloads++;if($this->during!==null)($this->during)();return $this->bytes;}
}

$roots=[];
/** Removes a test folder without ever following a link. */
function wipe(string $path):void{if(is_link($path)||is_file($path)){@unlink($path);return;}if(!is_dir($path))return;foreach(scandir($path) as $n)if($n!=='.'&&$n!=='..')wipe($path.'/'.$n);@rmdir($path);}
register_shutdown_function(static function()use(&$roots):void{foreach($roots as $root)wipe(dirname($root));});

function env(array $settings=[],?\Closure $free=null,int $quota=MediaLibrary::QUOTA):array
{
    global $roots;
    $db=PdoDb::memory();$clock=new FixedClock(1700000000);$config=new Config($settings,static fn(string $n):?string=>$n==='HASH_KEY'?'k':null);
    (new Migrator($db))->migrate();$store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);
    $base=sys_get_temp_dir().DIRECTORY_SEPARATOR.'bcc-media-'.bin2hex(random_bytes(6));mkdir($base);$root=$base.'/bakata-private-media';$roots[]=$root;
    $library=new MediaLibrary($store,$root,$free??static fn():float=>1e12,$quota);
    return ['db'=>$db,'clock'=>$clock,'config'=>$config,'store'=>$store,'root'=>$root,'library'=>$library,'inbound'=>new InboundProcessor($store,$config,$policy)];
}
/** One pass of the worker, as cron runs it. */
function pass(array $e,?Source $source):array{return (new Worker($e['store'],$e['inbound'],null,$e['clock'],null,null,$e['library'],$source))->run();}
/** A customer sends something; returns the local message id once the inbox is processed. */
function receive(array $e,string $type,?array $media=['id'=>'123456','mime_type'=>'image/jpeg'],string $user='CO.files',string $text=''):int
{
    static $n=0;$n++;
    $event=['kind'=>'message','key'=>'msg:'.$n,'wamid'=>'wamid.'.$n,'bsuid'=>$user,'phone'=>null,'type'=>$type,'text'=>$text];
    if($media!==null)$event['media']=$media;
    $e['inbound']->accept($event);
    foreach($e['store']->claim('inbox',10) as $job)ok($e['inbound']->processOne($job),'inbound job');
    return (int)$e['db']->one('SELECT id FROM '.$e['db']->table('messages').' WHERE wamid=?',['wamid.'.$n])['id'];
}
/** What the chat knows about the file of a message: pending, stored, too_large, no_space, unavailable or null. */
function state(array $e,int $id):?string
{
    $message=$e['db']->one('SELECT conversation_id FROM '.$e['db']->table('messages').' WHERE id=?',[$id]);
    foreach((new Inbox($e['store']))->thread((int)$message['conversation_id'],500)['messages'] as $m)if((int)$m['id']===$id)return $m['media_status'];
    return null;
}
/** @return list<string> */
function files(array $e):array{return array_values(array_map('basename',glob($e['root'].'/*')?:[]));}

// ---------------------------------------------------------------- S2: a private copy on receipt

$e=env();$source=new Source();
$id=receive($e,'image');
ok(state($e,$id)==='pending'&&$source->lookups===0,'a received file waits for the worker; the webhook path does not touch the network');
pass($e,$source);
ok(state($e,$id)==='stored'&&$source->lookups===1&&$source->downloads===1,'the worker stores it in the same minute');
ok(count(files($e))===1&&preg_match('/\A[a-f0-9]{32}\z/',files($e)[0])===1&&file_get_contents($e['root'].'/'.files($e)[0])==='bytes-1','one file, random name, no extension, exact bytes');
ok(trim((string)file_get_contents($e['root'].'/.htaccess'))==='Require all denied','the folder refuses web requests');
if(DIRECTORY_SEPARATOR==='/')ok((fileperms($e['root'])&0777)===0700&&(fileperms($e['root'].'/'.files($e)[0])&0777)===0600,'directory 0700 and file 0600');
pass($e,$source);
ok($source->lookups===1&&(int)$e['db']->one('SELECT COUNT(*) n FROM '.$e['db']->table('outbox'))['n']===0,'stored once, and nothing is sent');
foreach(['audio','video','document','sticker'] as $type)ok(state($e,receive($e,$type))==='pending',"$type is copied too");

// S6: text and other messages carry no file, and a media message without a usable id has none to fetch.
$e=env();$source=new Source();
$text=receive($e,'text',null,'CO.text','hola');$place=receive($e,'location',null,'CO.text','Calle 1');$bad=receive($e,'image',['id'=>'../etc'],'CO.text');
$run=pass($e,$source);
ok(state($e,$text)===null&&state($e,$place)===null&&state($e,$bad)===null&&$source->lookups===0&&$run['errors']===[]&&files($e)===[],'no file work for these');
ok($e['db']->one('SELECT body,type,status FROM '.$e['db']->table('messages').' WHERE id=?',[$text])===['body'=>'hola','type'=>'text','status'=>'received'],'text stored as before');
ok((int)$e['db']->one('SELECT COUNT(*) n FROM '.$e['db']->table('outbox'))['n']===0,'no message is queued');

// ---------------------------------------------------------------- S5 and store limits

$e=env();$source=new Source();$source->declared=16*1024*1024+1;
$id=receive($e,'video');pass($e,$source);
ok(state($e,$id)==='too_large'&&$source->downloads===0&&files($e)===[],'over 16 MB is not downloaded');
$e['clock']->advance(86400);pass($e,$source);ok($source->lookups===1,'and not asked again');
$e=env();$source=new Source();$source->declared=16*1024*1024;$id=receive($e,'video');pass($e,$source);
ok(state($e,$id)==='stored','exactly 16 MB is accepted');
$e=env();$source=new Source(str_repeat('a',16*1024*1024+1));$source->declared=10;$id=receive($e,'video');pass($e,$source);
ok(state($e,$id)==='too_large'&&files($e)===[],'the real size counts, whatever was declared');

$e=env([],null,10);$source=new Source('12345678');
$first=receive($e,'image');pass($e,$source);$second=receive($e,'image');pass($e,$source);
ok(state($e,$first)==='stored'&&state($e,$second)==='no_space'&&count(files($e))===1&&$source->downloads===1,'the store stops at its total limit');
// R3-001: a restore can bring back rows without their private files; only the missing file stops counting.
$e=env([],null,16);$source=new Source('12345678');
$a=receive($e,'image',user:'CO.restorea',text:'foto a');pass($e,$source);
$b=receive($e,'image',user:'CO.restoreb',text:'foto b');pass($e,$source);
$present=$e['root'].'/'.$e['library']->get($b)['file'];
unlink($e['root'].'/'.$e['library']->get($a)['file']);
$c=receive($e,'image',user:'CO.restorec',text:'foto c');$next=new Source('abcdefgh');$run=pass($e,$next);
ok($e['library']->get($a)['status']==='unavailable'&&$e['library']->get($b)['status']==='stored'&&$e['library']->get($c)['status']==='stored'
    &&is_file($present)&&$next->downloads===1,'R3-001: the missing row stops counting, the present file and new copy survive: '.json_encode($run));
ok($e['db']->one('SELECT body FROM '.$e['db']->table('messages').' WHERE id=?',[$a])['body']==='foto a'
    &&$e['library']->get($a)!==null,'R3-001: the message and its row are kept');
(new Privacy($e['store'],$e['config'],$e['library']))->purge($e['clock']->now()+1);
$e=env([],static fn():float=>(float)(MediaLibrary::FREE_FLOOR+5));$source=new Source('12345678');
$id=receive($e,'image');pass($e,$source);
ok(state($e,$id)==='no_space'&&$source->downloads===0&&files($e)===[],'the disk keeps 3 GiB free');
$free=1.0;$e=env([],static function()use(&$free):float{return $free;});$source=new Source();
$id=receive($e,'image');pass($e,$source);$free=1e12;$e['clock']->advance(300);pass($e,$source);
ok(state($e,$id)==='stored','space freed later: the file is still taken');
ok(MediaLibrary::QUOTA===1073741824&&MediaLibrary::FREE_FLOOR===3221225472,'1 GiB in total, 3 GiB free');

// ---------------------------------------------------------------- failures and retries

$e=env();$source=new Source();$source->sha=hash('sha256','other');
$id=receive($e,'image');pass($e,$source);
ok(state($e,$id)==='pending'&&files($e)===[],'bytes that do not match the checksum are not kept, not even half written');

$e=env();$source=new Source();$source->fail=new TransportException('down');
$id=receive($e,'image');$run=pass($e,$source);
ok(state($e,$id)==='pending'&&$run['inbox_failed']===0&&$run['errors']===[],'a network failure waits');
ok($e['db']->one('SELECT status FROM '.$e['db']->table('inbox'))['status']==='done','the inbox job is never replayed because of a file');
pass($e,$source);ok($source->lookups===1,'not retried at once');
for($hour=0;$hour<30;$hour++){$e['clock']->advance(3600);pass($e,$source);}
$source->fail=null;for($hour=0;$hour<24&&state($e,$id)!=='stored';$hour++){$e['clock']->advance(3600);pass($e,$source);}
ok(state($e,$id)==='stored','a day without network does not use up the retries');

$e=env();$source=new Source();$source->fail=new MetaApiException('gone',404,100,false);$start=$e['clock']->now();$last=0;
$id=receive($e,'image');
for($i=0;$i<24*9;$i++){$before=$source->lookups;pass($e,$source);if($source->lookups>$before)$last=$e['clock']->now()-$start;$e['clock']->advance(3600);}
ok(state($e,$id)==='unavailable'&&$source->lookups===10&&$last>5*86400&&$last<7*86400,'retries are spread over Meta\'s 7 days and then it gives up: '.$source->lookups.' '.$last);

$e=env();$source=new Source();$id=receive($e,'image');$e['clock']->advance(7*86400+1);pass($e,$source);
ok(state($e,$id)==='unavailable'&&$source->lookups===0,'after 7 days Meta no longer has it');
$e=env();$id=receive($e,'image');for($i=0;$i<20;$i++){pass($e,null);$e['clock']->advance(3600);}
$source=new Source();pass($e,$source);ok(state($e,$id)==='stored','without the access token no attempt is spent');

// ---------------------------------------------------------------- the worker's budget and switches

$e=env([],null);$source=new Source();$source->during=static function()use($e):void{$e['clock']->advance(40);};
$a=receive($e,'image');$b=receive($e,'image');pass($e,$source);
ok($source->downloads===1&&state($e,$a)==='stored'&&state($e,$b)==='pending','a slow file leaves the rest for the next pass');
pass($e,$source);ok(state($e,$b)==='stored','which takes it');
$e=env();$source=new Source();receive($e,'image');receive($e,'image');pass($e,$source);ok($source->downloads===2,'quick files go in one pass, one after another');
$e=env();receive($e,'image');$off=new Config([],static fn(string $n):?string=>$n==='HASH_KEY'?'k':null,true);$source=new Source();
$store=new Store($e['db'],$e['clock'],$off);(new Worker($store,$e['inbound'],null,$e['clock'],null,null,$e['library'],$source))->run();
ok($source->lookups===0,'the kill switch stops downloads too');

// Files never hold back what is already waiting: they come after the automations and the queued messages.
final class Silent implements WorkflowNotifier{public function notify(int $userId,string $subject,string $body,int $conversationId=0):bool{return true;}}
/** Two queued replies and two automations that are due, plus two files to copy. */
$busy=static function():array{
    $e=env(['monthly_budget_minor'=>100000]);$policy=new Policy($e['store'],$e['config'],$e['clock']);
    $flows=new WorkflowStore($e['store']);
    $graph=['version'=>1,'nodes'=>[['id'=>'a','type'=>'trigger.waiting','x'=>0,'y'=>0,'config'=>['minutes'=>5]],['id'=>'r','type'=>'action.reply','x'=>200,'y'=>0,'config'=>['text'=>'Ya te atendemos']]],'edges'=>[['from'=>'a','out'=>'main','to'=>'r']]];
    $flow=$flows->save(null,'Espera',$graph,'wp:1',1);ok($flows->setActive($flow,true,'wp:1')===[],'the automation is active');
    $ids=[receive($e,'image',user:'CO.one'),receive($e,'image',user:'CO.two')];$e['clock']->advance(360);
    foreach(['CO.one','CO.two'] as $i=>$user)$e['store']->enqueue('intent:'.$i,(int)$e['store']->contact($user,null)['id'],'service','text',['messaging_product'=>'whatsapp','type'=>'text','text'=>['body'=>'hola']],'test');
    $sender=new SimulatedSender();
    $worker=static fn(MediaSource $source):Worker=>new Worker($e['store'],$e['inbound'],new Dispatcher($e['store'],$policy,$e['config'],$e['clock'],$sender,new CircuitBreaker($e['store'],$e['config'],$e['clock']),new BudgetGuard($e['store'],$e['config'])),
        $e['clock'],new WorkflowEngine($e['store'],$policy,$e['config'],$e['clock'],new Silent()),null,$e['library'],$source);
    return [$e,$ids,$sender,$worker];
};
/** A Meta that takes the given seconds on each lookup and then times out, noting how many messages had left when asked. */
final class Slow implements MediaSource
{
    /** @var list<int> */
    public array $seen=[];
    public function __construct(private FixedClock $clock,private SimulatedSender $sender,private array $seconds){}
    public function media(string $mediaId): array{$this->seen[]=count($this->sender->sent);$this->clock->advance($this->seconds[count($this->seen)-1]??0);throw new TransportException('timeout');}
    public function download(array $media): string{throw new TransportException('timeout');}
}
foreach([[[20,30],1],[[5,50],2],[[10,50],2],[[11,50],1]] as [$seconds,$lookups]){
    [$e,$ids,$sender,$worker]=$busy();$source=new Slow($e['clock'],$sender,$seconds);$start=$e['clock']->now();
    $run=$worker($source)->run();$case=implode('+',$seconds);
    ok(($run['outbox']['sent']??0)===4&&count($sender->sent)===4&&($run['workflows']['done']??0)===2,"slow files $case: both queued replies and both automations leave in the same pass: ".json_encode($run));
    ok($source->seen===array_fill(0,$lookups,4),"slow files $case: files are asked for only afterwards, while enough of the pass is left: ".json_encode($source->seen));
    ok($e['clock']->now()-$start<=Worker::BUDGET_SECONDS,"slow files $case: the pass stays inside its budget");
}
// A pass already spent on the inbox or the messages leaves the files, and their attempts, for the next one.
[$e,$ids,$sender,$worker]=$busy();$source=new Slow($e['clock'],$sender,[]);
final class Tardy implements \Bakata\Core\WhatsApp\Sender{public function __construct(private SimulatedSender $inner,private FixedClock $clock,private int $seconds=3){}public function send(array $job,array $contact):\Bakata\Core\WhatsApp\SendResult{$this->clock->advance($this->seconds);return $this->inner->send($job,$contact);}}
$policy=new Policy($e['store'],$e['config'],$e['clock']);
(new Worker($e['store'],$e['inbound'],new Dispatcher($e['store'],$policy,$e['config'],$e['clock'],new Tardy($sender,$e['clock']),new CircuitBreaker($e['store'],$e['config'],$e['clock']),new BudgetGuard($e['store'],$e['config'])),
    $e['clock'],new WorkflowEngine($e['store'],$policy,$e['config'],$e['clock'],new Silent()),null,$e['library'],$source))->run();
ok(count($sender->sent)===4&&$source->seen===[]&&(int)$e['library']->get($ids[0])['attempts']===0,'after 12 s of sending no file is started');
$worker($source)->run();ok($source->seen===[4,4],'the next pass takes them');

// Sends that never let a pass be free in its first seconds cannot starve a file: overdue, it gets one try per pass.
/** Files received now, then one pass a minute, each with one queued reply that takes 11 s. */
$loaded=static function(Source $source,int $files):array{
    $e=env(['monthly_budget_minor'=>100000]);$policy=new Policy($e['store'],$e['config'],$e['clock']);
    $ids=[];for($i=0;$i<$files;$i++)$ids[]=receive($e,'image',user:'CO.load');
    $contact=(int)$e['store']->contact('CO.load',null)['id'];$sender=new SimulatedSender();
    $worker=new Worker($e['store'],$e['inbound'],new Dispatcher($e['store'],$policy,$e['config'],$e['clock'],new Tardy($sender,$e['clock'],11),new CircuitBreaker($e['store'],$e['config'],$e['clock']),new BudgetGuard($e['store'],$e['config'])),
        $e['clock'],null,null,$e['library'],$source);
    $minute=static function()use($e,$contact,$sender,$worker):void{
        static $n=0;$n++;$start=$e['clock']->now();$before=count($sender->sent);
        $e['db']->update('contacts',['last_inbound_at'=>$start],['id'=>$contact]); // the customer keeps the chat open
        $e['store']->enqueue('load:'.$n,$contact,'service','text',['messaging_product'=>'whatsapp','type'=>'text','text'=>['body'=>'hola']],'test');
        $run=$worker->run();
        ok($run['errors']===[]&&count($sender->sent)===$before+1,"minute $n: the queued reply leaves: ".json_encode($run));
        $e['clock']->advance(max(0,60-($e['clock']->now()-$start)));
    };
    return [$e,$ids,$minute,$sender];
};
$source=new Source();[$e,[$id],$minute,$sender]=$loaded($source,1);$received=$e['clock']->now();
for($m=0;$m<7*1440+5&&state($e,$id)==='pending';$m++)$minute();
$waited=$e['clock']->now()-$received;
ok(state($e,$id)==='stored','under sustained sends a healthy file is stored before Meta drops it: '.state($e,$id).' after '.$waited.' s, attempts '.$e['library']->get($id)['attempts']);
ok($waited>3600&&$waited<=3600+180&&$source->lookups===1,'after waiting about an hour, not before: '.$waited);
ok(count($sender->sent)===$m,'every queued reply was sent');
// Several overdue files: one per pass, and only after that pass has sent.
$source=new Source();[$e,$ids,$minute,$sender]=$loaded($source,3);
$seen=[];$source->during=static function()use(&$seen,$sender):void{$seen[]=count($sender->sent);};
for($m=0;$m<60;$m++)$minute();
ok($seen===[],'within the hour the 10 s rule holds');
for($m=0;$m<3;$m++)$minute();
ok($seen===[61,62,63],'one per pass, after the send: '.json_encode($seen));

// R4-001: late overdue passes must not push the last attempt beyond Meta's seven days.
$source=new Source();$source->fail=new TransportException('down');
[$e,[$id],$minute]=$loaded($source,1);$received=$e['clock']->now();$times=[];$lastDue=0;
for($m=0;$m<7*1440+5&&$e['library']->get($id)['status']==='pending';$m++){
    if($e['clock']->now()-$received>=6*86400)$source->fail=null;
    $lastDue=(int)$e['library']->get($id)['next_attempt_at'];$before=$source->lookups;$minute();
    if($source->lookups>$before){$times[]=$e['clock']->now()-$received;if($source->lookups>$before+1)ok(false,'R4-001: no same-pass burst');}
}
$row=$e['library']->get($id);
ok($lastDue<=$received+7*86400-Worker::MEDIA_PATIENCE-120,'R4-001: the last attempt is due before Meta expiry, with the overdue/cron margin: '.($lastDue-$received));
ok($row['status']==='stored'&&$source->downloads===1&&$source->lookups===10&&count($times)===10,'R4-001: the copy arrives on the last attempt and no pass asks twice: '.json_encode($times));

// R4-002: media holds only its own lease, so the next minute's text can still take the worker lease.
$e=env();$source=new Source();$id=receive($e,'image');
$workerLease=null;$mediaHeld=false;
$source->during=static function()use($e,&$workerLease,&$mediaHeld):void{
    $workerLease=$e['store']->acquireLease(Worker::LEASE_KEY,Worker::LEASE_SECONDS);
    $mediaHeld=$e['db']->one('SELECT n FROM '.$e['db']->table('counters').' WHERE k=?',['media:lease'])!==null;
};
$run=pass($e,$source);
ok($workerLease!==null,'R4-002: the worker lease is free while media downloads: '.json_encode($run));
ok($mediaHeld,'R4-002: the media lease stays held during the download');
ok($e['library']->get($id)['status']==='stored'&&$e['db']->one('SELECT n FROM '.$e['db']->table('counters').' WHERE k=? AND n=?',[Worker::LEASE_KEY,$workerLease])!==null,'R4-002: the file is stored and the media pass releases only its own lease');
if($workerLease!==null)$e['store']->releaseLease(Worker::LEASE_KEY,$workerLease);

$e=env();$old=receive($e,'image',user:'CO.old');pass($e,new Source('old'));
$e['clock']->advance(181*86400);$new=receive($e,'image',user:'CO.new');pass($e,new Source('new'));
(new Privacy($e['store'],$e['config'],$e['library']))->purge($e['clock']->now()-180*86400);
ok(count(files($e))===1&&file_get_contents($e['root'].'/'.files($e)[0])==='new'&&state($e,$new)==='stored','retention removes the file with its message');
ok($e['library']->get($old)===null,'and forgets it');

$e=env();$a=receive($e,'image',user:'CO.a');$b=receive($e,'image',user:'CO.b');pass($e,new Source('keep'));
$contact=$e['store']->contact('CO.a',null);(new Privacy($e['store'],$e['config'],$e['library']))->eraseContact((int)$contact['id'],'test');
ok($e['library']->get($a)===null&&state($e,$b)==='stored'&&count(files($e))===1,'erasing a customer removes only their files');

$e=env();$source=new Source();$id=receive($e,'image',user:'CO.race');
$source->during=static function()use($e):void{(new Privacy($e['store'],$e['config'],$e['library']))->eraseContact((int)$e['store']->contact('CO.race',null)['id'],'test');};
pass($e,$source);ok(files($e)===[]&&$e['library']->get($id)===null,'a file erased while it was downloading does not stay');

$e=env();$id=receive($e,'image');pass($e,new Source());$kept=files($e)[0];
foreach(['aaaa'=>7200,'bbbb.part'=>7200,'cccc'=>10] as $name=>$age){file_put_contents($e['root'].'/'.$name,'x');touch($e['root'].'/'.$name,time()-$age);}
touch($e['root'].'/'.$kept,time()-7200);
(new Privacy($e['store'],$e['config'],$e['library']))->purge($e['clock']->now()-180*86400);
$left=files($e);sort($left);$want=['cccc',$kept];sort($want);
ok($left===$want&&is_file($e['root'].'/.htaccess'),'stale orphans and half downloads are swept; fresh ones and the guard stay');

// Files live 180 days at most, whatever the message retention says; a shorter retention still applies.
$e=env(['retention_days'=>365]);$old=receive($e,'image',user:'CO.cap',text:'foto vieja');pass($e,new Source('old'));
$e['clock']->advance(2*86400);$young=receive($e,'image',user:'CO.cap2');pass($e,new Source('young'));
$e['clock']->advance(178*86400+1);
ok($e['library']->response($old)===null&&state($e,$old)==='unavailable'&&$e['library']->response($young)!==null,'past 180 days a file is not shown or served, even before the daily task runs');
(new Privacy($e['store'],$e['config'],$e['library']))->purge($e['clock']->now()-365*86400);
ok($e['library']->get($old)===null&&count(files($e))===1&&file_get_contents($e['root'].'/'.files($e)[0])==='young'&&state($e,$young)==='stored','the daily task deletes it although messages are kept a year');
ok($e['db']->one('SELECT body FROM '.$e['db']->table('messages').' WHERE id=?',[$old])['body']==='foto vieja','the message and its text stay');
$e=env(['retention_days'=>30]);$id=receive($e,'image');pass($e,new Source());$e['clock']->advance(31*86400);
(new Privacy($e['store'],$e['config'],$e['library']))->purge($e['clock']->now()-30*86400);
ok($e['library']->get($id)===null&&files($e)===[],'a shorter retention removes the file sooner');

// ---------------------------------------------------------------- nothing outside the store is read, written or removed

if(DIRECTORY_SEPARATOR==='/'){
    $outside=static function(array $e):string{$dir=dirname($e['root']).'/outside';mkdir($dir);file_put_contents($dir.'/secret','outside');touch($dir.'/secret',time()-7200);return $dir;};
    $erase=static function(array $e,string $user):void{(new Privacy($e['store'],$e['config'],$e['library']))->eraseContact((int)$e['store']->contact($user,null)['id'],'test');};
    $purge=static function(array $e):void{(new Privacy($e['store'],$e['config'],$e['library']))->purge($e['clock']->now()+1);};

    // A stored file replaced by a link.
    $e=env();$id=receive($e,'image',user:'CO.link');pass($e,new Source());$out=$outside($e);$path=$e['root'].'/'.$e['library']->get($id)['file'];
    unlink($path);symlink($out.'/secret',$path);
    ok($e['library']->response($id)===null,'a linked file is not served');
    $erase($e,'CO.link');ok(file_get_contents($out.'/secret')==='outside'&&is_link($path),'nor deleted through');

    // The store folder itself replaced by a link.
    $e=env();$id=receive($e,'image',user:'CO.root');pass($e,new Source());$file=$e['library']->get($id)['file'];$out=$outside($e);
    rename($e['root'],$out.'/moved');symlink($out.'/moved',$e['root']);file_put_contents($out.'/moved/orphan','x');touch($out.'/moved/orphan',time()-7200);
    $snapshot=static function()use($out):array{$a=[];foreach(glob($out.'/moved/{,.}[!.]*',GLOB_BRACE) as $f)$a[basename($f)]=file_get_contents($f);return $a;};$before=$snapshot();
    ok($e['library']->response($id)===null,'a linked store serves nothing');
    $next=receive($e,'image',user:'CO.root2');pass($e,new Source('new'));
    ok(state($e,$next)==='pending'&&$snapshot()===$before,'nor receives anything');
    $erase($e,'CO.root');ok($snapshot()===$before,'erasure does not delete through it');
    $purge($e);ok($snapshot()===$before&&isset($before[$file],$before['orphan']),'retention and the sweep do not either');

    // A link where the half download would be written.
    $e=env();$id=receive($e,'image');pass($e,null);$out=$outside($e);mkdir($e['root']);
    $part=$e['root'].'/'.$e['library']->get($id)['file'].'.part';symlink($out.'/secret',$part);
    pass($e,new Source('evil'));
    ok(file_get_contents($out.'/secret')==='outside'&&state($e,$id)==='pending','a linked half file is not written through');

    // A dangling link where the guard would be written.
    $e=env();$id=receive($e,'image');$out=$outside($e);mkdir($e['root']);symlink($out.'/created',$e['root'].'/.htaccess');
    pass($e,new Source());ok(!file_exists($out.'/created')&&state($e,$id)==='pending'&&files($e)===[],'no guard is written through a link, and without a real one nothing is stored');

    // A linked folder inside the store.
    $e=env();$id=receive($e,'image',user:'CO.sub');pass($e,new Source());$out=$outside($e);symlink($out,$e['root'].'/sub');
    $purge($e);$erase($e,'CO.sub');ok(file_get_contents($out.'/secret')==='outside'&&is_link($e['root'].'/sub'),'a linked subfolder is left alone');
}

// ---------------------------------------------------------------- schema and Meta client

ok(Schema::VERSION===3,'schema version 3');
$db=PdoDb::memory();(new Migrator($db))->migrate();$db->exec('DROP TABLE '.$db->table('media_files'));$db->exec('UPDATE '.$db->table('meta').' SET v=? WHERE k=?',['2','schema_version']);
$db->insert('messages',['body'=>'antes']);
ok((new Migrator($db))->migrate()===3&&$db->all('SELECT * FROM '.$db->table('media_files'))===[]&&$db->one('SELECT body FROM '.$db->table('messages'))['body']==='antes','from version 2 the table is added and nothing else changes');

$config=new Config(['phone_number_id'=>'123456789'],static fn(string $n):?string=>$n==='ACCESS_TOKEN'?'token':null);
$http=new FakeTransport();$http->push(new HttpResponse(200,'{"url":"u","mime_type":"m","sha256":"s","file_size":1}'));
(new CloudApi($config,$http))->media('99887766');
ok($http->requests[0]['url']==='https://graph.facebook.com/v24.0/99887766?phone_number_id=123456789','metadata is asked for the configured number');

$GLOBALS['sent']=[];
final class RemoteError{public function __construct(private string $code){}public function get_error_code():string{return $this->code;}}
$GLOBALS['remote']=null;
function wp_remote_request(string $url,array $args):mixed{$GLOBALS['sent'][]=$args;return $GLOBALS['remote']??[];}
function is_wp_error(mixed $v):bool{return $v instanceof RemoteError;}
function wp_remote_retrieve_response_code(array $r):int{return 200;}
function wp_remote_retrieve_body(array $r):string{return '';}
(new WpHttpTransport())->request('GET','https://lookaside.fbsbx.com/x',[],null,30);
(new WpHttpTransport())->request('GET','https://graph.facebook.com/x',[],null,15);
ok($GLOBALS['sent'][0]['limit_response_size']===16*1024*1024+1&&$GLOBALS['sent'][1]['limit_response_size']===6*1024*1024,'only the media host may answer with a whole file');


// A file over 16 MB whose size Meta did not declare is too large, not a failure to retry.
$api=new Config(['phone_number_id'=>'123456789'],static fn(string $n):?string=>$n==='ACCESS_TOKEN'?'token':null);
$meta=new HttpResponse(200,'{"url":"https://lookaside.fbsbx.com/x","mime_type":"video/mp4","sha256":""}');
$fetch=static function(array $e,HttpResponse|\Throwable ...$answers)use($api):array{
    $http=new FakeTransport();foreach($answers as $a)$http->push($a);$run=pass($e,null);unset($run);
    (new Worker($e['store'],$e['inbound'],null,$e['clock'],null,null,$e['library'],new CloudApi($api,$http)))->run();return $http->requests;
};
$e=env();$id=receive($e,'video');$fetch($e,$meta,new HttpResponse(200,str_repeat('a',16*1024*1024+1)));
ok(state($e,$id)==='too_large'&&files($e)===[],'undeclared and over 16 MB: the chat says it is too large');
$e['clock']->advance(3600);ok($fetch($e,$meta)===[],'and it is not asked again');
$e=env();$id=receive($e,'video');$fetch($e,$meta,new TransportException('HTTP transport failure: timeout'));
ok(state($e,$id)==='pending','a network failure still retries');
// The same through the commerce proxy, which stops the transfer at the limit and says so.
$too=null;$GLOBALS['remote']=new RemoteError('commerce_proxy_media_too_large');
try{(new WpHttpTransport())->request('GET','https://lookaside.fbsbx.com/x',[],null,30);}catch(\Throwable $x){$too=get_class($x);}
ok($too===MediaTooLargeException::class,'the proxy refusal for size is not a network failure: '.$too);
$GLOBALS['remote']=new RemoteError('commerce_proxy_transport');
try{(new WpHttpTransport())->request('GET','https://lookaside.fbsbx.com/x',[],null,30);}catch(\Throwable $x){$too=get_class($x);}
ok($too===TransportException::class,'any other proxy failure is');

echo "BCC media store: OK\n";
