<?php
// Incoming files are copied into a private store on receipt, within limits, and removed with the chat.
declare(strict_types=1);
$d=__DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/';
foreach(['Contracts','DryRun','Config','Meta','Store','Policy','Outbox','Commerce','Automation','AgentProviders','Inbound','Worker','Inbox','Media'] as $f)require_once $d.$f.'.php';
use Bakata\Core\WhatsApp\{CloudApi,Config,FakeTransport,FixedClock,HttpResponse,InboundProcessor,Inbox,MediaLibrary,MediaSource,MetaApiException,Migrator,PdoDb,Policy,Privacy,Schema,Store,TransportException,Worker,WpHttpTransport};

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
register_shutdown_function(static function()use(&$roots):void{foreach($roots as $root){foreach(glob($root.'/{,.}[!.]*',GLOB_BRACE)?:[] as $f)@unlink($f);@rmdir($root);@rmdir(dirname($root));}});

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

// ---------------------------------------------------------------- retention and erasure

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
function wp_remote_request(string $url,array $args):array{$GLOBALS['sent'][]=$args;return [];}
function is_wp_error(mixed $v):bool{return false;}
function wp_remote_retrieve_response_code(array $r):int{return 200;}
function wp_remote_retrieve_body(array $r):string{return '';}
(new WpHttpTransport())->request('GET','https://lookaside.fbsbx.com/x',[],null,30);
(new WpHttpTransport())->request('GET','https://graph.facebook.com/x',[],null,15);
ok($GLOBALS['sent'][0]['limit_response_size']===16*1024*1024+1&&$GLOBALS['sent'][1]['limit_response_size']===6*1024*1024,'only the media host may answer with a whole file');

echo "BCC media store: OK\n";
