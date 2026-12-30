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
/** One pass of the media command, as the timer runs it. */
function pass(array $e,?MediaSource $source):array{return $e['library']->run($source);}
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
ok(state($e,$id)==='pending'&&$run['errors']===[],'a network failure waits');
ok($e['db']->one('SELECT status FROM '.$e['db']->table('inbox'))['status']==='done','the inbox job is never replayed because of a file');
pass($e,$source);ok($source->lookups===1,'not retried at once');
for($hour=0;$hour<30;$hour++){$e['clock']->advance(3600);pass($e,$source);}
$source->fail=null;for($hour=0;$hour<24&&state($e,$id)!=='stored';$hour++){$e['clock']->advance(3600);pass($e,$source);}
ok(state($e,$id)==='stored','a day without network does not use up the retries');

$e=env();$source=new Source();$source->fail=new MetaApiException('gone',404,100,false);$start=$e['clock']->now();$last=0;
$id=receive($e,'image');
for($i=0;$i<24*9;$i++){$before=$source->lookups;pass($e,$source);if($source->lookups>$before)$last=$e['clock']->now()-$start;$e['clock']->advance(3600);}
ok(state($e,$id)==='unavailable'&&$source->lookups===10&&$last>5*86400&&$last<7*86400,'retries are spread over Meta\'s 7 days and then it gives up: '.$source->lookups.' '.$last);

// Meta comes back on day 6 while every pass is an hour late: ten lookups, one download, never two attempts in one pass.
$e=env();$source=new Source();$source->fail=new TransportException('down');$start=$e['clock']->now();$id=receive($e,'image');$times=[];
for($i=0;$i<24*7&&state($e,$id)==='pending';$i++){
    if($e['clock']->now()-$start>=6*86400)$source->fail=null;
    $before=$source->lookups;pass($e,$source);if($source->lookups>$before)$times[]=$e['clock']->now()-$start;if($source->lookups>$before+1)ok(false,'a burst');
    $e['clock']->advance(3600);
}
ok(state($e,$id)==='stored'&&$source->lookups===10&&$source->downloads===1&&count($times)===10&&count(files($e))===1,'recovery on day 6 stores one copy with ten lookups: '.state($e,$id).' '.json_encode($times));
ok($times[9]>=6*86400&&$times[9]<7*86400&&min(array_map(static fn(int $a,int $b):int=>$b-$a,array_slice($times,0,9),array_slice($times,1)))>=3600,'the last lookup is after day 6, before day 7, and no pass asks twice: '.json_encode($times));
// The schedule on time is unchanged, and a late attempt is never sooner than 60 s.
$e=env();$source=new Source();$source->fail=new TransportException('down');$id=receive($e,'image');pass($e,$source);
$next=static fn(array $e,int $id):int=>(int)$e["library"]->get($id)["next_attempt_at"]-$e["clock"]->now();
ok($next($e,$id)===300,'the first wait is 5 minutes');$e['clock']->advance(300);pass($e,$source);ok($next($e,$id)===1800,'and then 30 minutes');
// A pass that runs exactly when due keeps the complete original schedule, up to the tenth and last lookup.
$e=env();$source=new Source();$source->fail=new TransportException('down');$id=receive($e,'image');
foreach([300,1800,7200,21600,43200,86400,86400,172800,172800] as $attempt=>$wait){
    pass($e,$source);
    ok((int)$e['library']->get($id)['attempts']===$attempt+1&&$next($e,$id)===$wait,'on-time lookup '.($attempt+1).' keeps its '.$wait.' s wait');
    $e['clock']->advance($wait);
}
pass($e,$source);
ok(state($e,$id)==='unavailable'&&$source->lookups===10,'the tenth on-time lookup gives up on the provider failure: '.state($e,$id));
$e=env();$source=new Source();$source->fail=new TransportException('down');$id=receive($e,'image');
$e['db']->update('media_files',['attempts'=>8,'created_at'=>$e['clock']->now()-7*86400+100],['id'=>(int)$e['library']->get($id)['id']]);pass($e,$source);
ok((int)$e['library']->get($id)['attempts']===9&&$next($e,$id)===60,'a pass too late for the schedule still waits 60 s, not 0: '.$next($e,$id));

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
$store=new Store($e['db'],$e['clock'],$off);$run=(new MediaLibrary($store,$e['root'],static fn():float=>1e12))->run($source);
ok($source->lookups===0&&($run['skipped']??'')==='kill_switch','the kill switch stops downloads too');

// S3. One worker pass stores a new text exactly once; the media pass starts only after that and keeps one copy.
$e=env();$e['inbound']->accept(['kind'=>'message','key'=>'msg:once','wamid'=>'wamid.once','bsuid'=>'CO.once','phone'=>null,'type'=>'image','text'=>'hola','media'=>['id'=>'123456','mime_type'=>'image/jpeg']]);
$worker=new Worker($e['store'],$e['inbound'],null,$e['clock']);$run=$worker->run();
$id=(int)$e['db']->one('SELECT id FROM '.$e['db']->table('messages').' WHERE wamid=?',['wamid.once'])['id'];
$messages=static fn():int=>(int)$e['db']->one('SELECT COUNT(*) n FROM '.$e['db']->table('messages').' WHERE wamid=?',['wamid.once'])['n'];
ok($run['inbox']===1&&$run['inbox_failed']===0&&$messages()===1&&state($e,$id)==='pending'&&!array_key_exists('media',$run),'the worker stores the text once and leaves the file pending');
$source=new Source();$seen=[];
$source->during=static function()use($messages,&$seen):void{$seen[]=$messages();};
$media=$e['library']->run($source);
ok($seen===[1]&&$source->lookups===1&&$source->downloads===1&&state($e,$id)==='stored'&&count(files($e))===1&&$media['errors']===[],'the download starts after the text and keeps one copy');
$worker->run();$e['library']->run($source);
ok($messages()===1&&$source->lookups===1&&$source->downloads===1&&count(files($e))===1,'repeating both passes neither repeats the text nor downloads a second copy');

// The message worker never copies files: a pass takes the automations and the queued messages and leaves files alone.
// The media pass copies them afterwards, under its own lease, and sends nothing.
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
    $worker=static fn():Worker=>new Worker($e['store'],$e['inbound'],new Dispatcher($e['store'],$policy,$e['config'],$e['clock'],$sender,new CircuitBreaker($e['store'],$e['config'],$e['clock']),new BudgetGuard($e['store'],$e['config'])),
        $e['clock'],new WorkflowEngine($e['store'],$policy,$e['config'],$e['clock'],new Silent()));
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
    [$e,$ids,$sender,$worker]=$busy();$source=new Slow($e['clock'],$sender,$seconds);
    $run=$worker()->run();$case=implode('+',$seconds);
    ok(($run['outbox']['sent']??0)===4&&count($sender->sent)===4&&($run['workflows']['done']??0)===2,"slow files $case: both queued replies and both automations leave in the worker pass: ".json_encode($run));
    ok(!array_key_exists('media',$run)&&$source->seen===[]&&(int)$e['library']->get($ids[0])['attempts']===0,"slow files $case: the worker pass does not touch files");
    $start=$e['clock']->now();$media=$e['library']->run($source);
    ok($source->seen===array_fill(0,$lookups,4)&&($media['errors']??null)===[],"slow files $case: the media pass asks for as many as fit: ".json_encode($source->seen));
    ok(count($sender->sent)===4&&$e['clock']->now()-$start<=MediaLibrary::BUDGET_SECONDS,"slow files $case: the media pass sends nothing and stays inside its budget");
}

// The two passes have their own leases: neither waits for the other.
[$e,$ids,$sender,$worker]=$busy();$source=new Source();
$mediaLease=$e['store']->acquireLease(MediaLibrary::LEASE_KEY,150);ok($mediaLease!==null&&MediaLibrary::LEASE_KEY==='media:lease'&&MediaLibrary::LEASE_KEY!==Worker::LEASE_KEY,'the media lease has its own key');
$run=$worker()->run();ok(!isset($run['skipped'])&&($run['outbox']['sent']??0)===4,'a media pass in progress does not stop the worker');
ok(($e['library']->run($source)['skipped']??'')==='lease'&&$source->lookups===0&&(int)$e['library']->get($ids[0])['attempts']===0,'a second media pass skips without spending an attempt');
$e['store']->releaseLease(MediaLibrary::LEASE_KEY,$mediaLease);
$workerLease=$e['store']->acquireLease(Worker::LEASE_KEY,150);
$run=$e['library']->run($source);ok(!isset($run['skipped'])&&$source->downloads===2&&state($e,$ids[0])==='stored','a worker pass in progress does not stop the media pass');
ok($e['db']->one('SELECT n FROM '.$e['db']->table('counters').' WHERE k=?',[MediaLibrary::LEASE_KEY])===null&&$e['db']->one('SELECT n FROM '.$e['db']->table('counters').' WHERE k=?',[Worker::LEASE_KEY])!==null,'the media pass releases only its own lease');
$e['store']->releaseLease(Worker::LEASE_KEY,$workerLease);
$e=env();$source=new Source();receive($e,'image');receive($e,'image',user:'CO.other');$stuck=$e['store']->acquireLease(MediaLibrary::LEASE_KEY,150);
$e['clock']->advance(151);$run=$e['library']->run($source);ok($source->downloads===2&&!isset($run['skipped']),'a lease left by a dead pass expires on its own');
unset($stuck);

// Nothing but files changes in a media pass: queued messages, events and automations stay as they were.
[$e,$ids,$sender,$worker]=$busy();$e['inbound']->accept(['kind'=>'message','key'=>'msg:wait','wamid'=>'wamid.wait','bsuid'=>'CO.wait','phone'=>null,'type'=>'text','text'=>'hola']);
$tables=['inbox','outbox','workflow_runs','campaigns'];$count=static function(array $e)use($tables):array{$n=[];foreach($tables as $t)$n[$t]=json_encode($e['db']->all('SELECT * FROM '.$e['db']->table($t)));return $n;};
$before=$count($e);$e['library']->run(new Source());
ok($count($e)===$before&&count($sender->sent)===0,'a media pass leaves inbox, automations, outbox and campaigns untouched and sends nothing');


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

// ---------------------------------------------------------------- a restored backup: rows without files do not hold the quota

/** Files of 8 bytes in a 20 byte quota, then the folder is restored without the first one. */
$restored=static function(?\Closure $free=null):array{
    $e=env([],$free,20);$ids=[];foreach(['a','b'] as $n)$ids[$n]=receive($e,'image',user:'CO.'.$n,text:'foto '.$n);
    pass($e,new Source('same-byt'));$ids['c']=receive($e,'image',user:'CO.c',text:'foto c');
    $e['paths']=[];foreach(['a','b'] as $n)$e['paths'][$n]=$e['root'].'/'.$e['library']->get($ids[$n])['file'];
    return [$e,$ids];
};
[$e,$ids]=$restored();ok(state($e,$ids['a'])==='stored'&&state($e,$ids['b'])==='stored'&&state($e,$ids['c'])==='pending','two files stored, 16 of 20 bytes');
unlink($e['paths']['a']);
$run=pass($e,new Source('cccccccc'));
ok(state($e,$ids['a'])==='unavailable'&&state($e,$ids['b'])==='stored'&&state($e,$ids['c'])==='stored'&&is_file($e['paths']['b']),'the row whose file is gone is given up, the present file stays and the new one fits');
$thread=(new Inbox($e['store']))->thread((int)$e['db']->one('SELECT conversation_id FROM '.$e['db']->table('messages').' WHERE id=?',[$ids['a']])['conversation_id'],500)['messages'];
ok(array_values(array_filter(array_column($thread,'body'),static fn($b)=>$b==='foto a'))!==[],'and its message is kept');
ok((int)$e['db']->one('SELECT SUM(size) n FROM '.$e['db']->table('media_files').' WHERE status=?',['stored'])['n']===16,'only files that exist count');
// Under the quota nothing is reconciled: a missing file is shown as gone by has(), but its row is not touched.
$e=env([],null,100);$id=receive($e,'image');pass($e,new Source());unlink($e['root'].'/'.$e['library']->get($id)['file']);receive($e,'image',user:'CO.2');pass($e,new Source('other'));
ok($e['library']->get($id)['status']==='stored','and not reconciled while there is room');
// The free-space floor still applies after reconciling.
$room=1e12;[$e,$ids]=$restored(static function()use(&$room):float{return $room;});$room=MediaLibrary::FREE_FLOOR+3;unlink($e['paths']['a']);pass($e,new Source('cccccccc'));
ok(state($e,$ids['a'])==='unavailable'&&state($e,$ids['c'])==='no_space','the free-space floor still stops a new file');

// Links are not "missing": they keep counting, and nothing is changed through them.
$probe=sys_get_temp_dir().DIRECTORY_SEPARATOR.'bcc-link-'.bin2hex(random_bytes(4));$canLink=@symlink(__FILE__,$probe);@unlink($probe);
if(!$canLink){echo "BCC media store: symlink controls SKIPPED (symlinks not permitted here)\n";}
else{
    [$e,$ids]=$restored();$out=dirname($e['root']).'/outside';mkdir($out);file_put_contents($out.'/secret','outside');
    unlink($e['paths']['a']);symlink($out.'/secret',$e['paths']['a']);
    pass($e,new Source('cccccccc'));
    ok($e['library']->get($ids['a'])['status']==='stored'&&state($e,$ids['c'])==='no_space'&&file_get_contents($out.'/secret')==='outside'&&is_link($e['paths']['a']),'a linked file still counts and is left alone, so the new one does not fit');
    // A dangling link is a link, not an absence.
    [$e,$ids]=$restored();unlink($e['paths']['a']);symlink(dirname($e['root']).'/nowhere',$e['paths']['a']);pass($e,new Source('cccccccc'));
    ok($e['library']->get($ids['a'])['status']==='stored'&&is_link($e['paths']['a'])&&state($e,$ids['c'])==='no_space','a dangling link is not reconciled either');
    // A linked folder: nothing is read or changed, every row stays stored.
    [$e,$ids]=$restored();$out=dirname($e['root']).'/moved';rename($e['root'],$out);symlink($out,$e['root']);
    pass($e,new Source('cccccccc'));
    ok($e['library']->get($ids['a'])['status']==='stored'&&$e['library']->get($ids['b'])['status']==='stored'&&count(glob($out.'/*')?:[])===2,'a linked folder leaves every row stored');
    unlink($e['root']);
}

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
    $snapshot=static function()use($out):array{$a=[];foreach(array_diff(scandir($out.'/moved'),['.','..']) as $n)$a[$n]=file_get_contents($out.'/moved/'.$n);return $a;};$before=$snapshot();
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
    pass($e,new CloudApi($api,$http));return $http->requests;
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
