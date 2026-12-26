<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Automation.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/AgentProviders.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Inbound.php';
use Bakata\Core\WhatsApp\{Agent,AgentProvider,CloudApi,CloudMediaIngestor,Config,DisabledMediaInterpreter,FakeTransport,FixedClock,InboundProcessor,MediaIngestor,MediaProcessor,MediaSource,Migrator,MockMediaInterpreter,PdoDb,Policy,Store};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC media: '.$label);}

final class FakeMediaSource implements MediaSource
{
    public int $mediaCalls=0;public int $downloadCalls=0;
    public function __construct(private array $facts=['mime_type'=>'audio/ogg','file_size'=>10],private string $bytes='audio-bytes'){}
    public function media(string $mediaId): array{$this->mediaCalls++;return $this->facts;}
    public function download(array $media): string{$this->downloadCalls++;return $this->bytes;}
}
final class FakeIngestor implements MediaIngestor
{
    public int $calls=0;
    public function __construct(private ?string $text='transcripción',private ?\Throwable $error=null){}
    public function ingest(array $event): ?string{$this->calls++;if($this->error!==null)throw $this->error;return $this->text;}
}
final class EchoAgent implements AgentProvider
{
    public array $inputs=[];
    public function answer(array $context,string $input,array $facts):array{$this->inputs[]=$input;return ['text'=>'eco:'.$input,'tool'=>null];}
}

// The official client must satisfy the media transport contract nominally.
$apiConfig=new Config(['phone_number_id'=>'123456789'],static fn(string $n):?string=>$n==='ACCESS_TOKEN'?'token':null);
co(new CloudApi($apiConfig,new FakeTransport()) instanceof MediaSource,'CloudApi implements MediaSource');

// Disabled by default: no download and no interpretation.
$off=new Config();
$interpreter=new MockMediaInterpreter('transcript','description');
$processor=new MediaProcessor($off,$interpreter);
co(!$processor->enabled()&&$processor->process('abc','audio/ogg')===null,'media AI disabled by default');
co($interpreter->calls===[],'interpreter not called when disabled');
$source=new FakeMediaSource();
co((new CloudMediaIngestor($source,$processor))->ingest(['media'=>['id'=>'123456']])===null,'ingestor returns null when disabled');
co($source->mediaCalls===0&&$source->downloadCalls===0,'no network fetch before the gate');

// Explicitly enabled in a synthetic environment.
$on=new Config(['ai_external'=>true,'ai_provider'=>'openai_compatible','media_ai'=>true],static fn(string $n):?string=>$n==='AI_API_KEY'?'key':null);
co($on->mediaAiAllowed(),'media gate open with explicit flags');
$interpreter=new MockMediaInterpreter('transcript','description');
$processor=new MediaProcessor($on,$interpreter);
co($processor->process('audio','audio/ogg')==='transcript','audio transcription');
co($processor->process('image','image/png')==='description','image description');
co(count($interpreter->calls)===2,'interpreter called once per media');
try{$processor->process('doc','application/pdf');co(false,'unsupported mime must fail');}catch(InvalidArgumentException){}
try{$processor->process('','audio/ogg');co(false,'empty media must fail');}catch(InvalidArgumentException){}
try{$processor->process(str_repeat('x',16*1024*1024+1),'audio/ogg');co(false,'oversize media must fail');}catch(InvalidArgumentException){}

// Download happens only with the gate open and a valid media id.
$source=new FakeMediaSource();
$ingestor=new CloudMediaIngestor($source,$processor);
co($ingestor->ingest(['media'=>['id'=>'123456']])==='transcript','media ingested and interpreted');
co($source->mediaCalls===1&&$source->downloadCalls===1,'one authenticated fetch');
co($ingestor->ingest(['media'=>['id'=>'../etc']])===null&&$source->mediaCalls===1,'invalid media id rejected before fetch');
co($ingestor->ingest(['text'=>'sin media'])===null,'no media means nothing to ingest');

function harness(?MediaIngestor $media,EchoAgent $echo,string $text='',array $mediaMeta=['id'=>'123456','mime_type'=>'audio/ogg','sha256'=>'x','voice'=>true]): array
{
    $db=PdoDb::memory();$clock=new FixedClock(1700000000);
    $config=new Config([],static fn(string $n):?string=>$n==='HASH_KEY'?'media-key':null);
    (new Migrator($db))->migrate();
    $store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);
    $inbound=new InboundProcessor($store,$config,$policy,new Agent($echo,$config,$store),$media);
    $event=['kind'=>'message','key'=>'msg:wamid.m','wamid'=>'wamid.m','bsuid'=>'CO.media','phone'=>'573001112233',
        'type'=>$mediaMeta===[]?'text':'audio','text'=>$text];
    if($mediaMeta!==[])$event['media']=$mediaMeta;
    $inbound->accept($event);
    return [$db,$store,$inbound,$store->claim('inbox')[0]];
}

// Media text becomes the agent input; the raw media is never stored as a body.
$echo=new EchoAgent();$fake=new FakeIngestor('hola desde audio');
[$db,$store,$inbound,$job]=harness($fake,$echo);
$inbound->processOne($job);
co($fake->calls===1&&$echo->inputs===['hola desde audio'],'transcript feeds the agent');
$history=$store->history(1);
co(count($history)===2&&$history[0]['body']===null&&$history[1]['body']==='eco:hola desde audio','inbound body stays empty and the draft is derived');
co(str_contains(json_encode($history[0]['media']),'123456'),'media metadata is retained without bytes');

// No ingestor: the agent only learns what kind of message arrived, so the customer is not left without an answer.
$echo=new EchoAgent();
[$db,$store,$inbound,$job]=harness(null,$echo);
$inbound->processOne($job);
co($echo->inputs===['[audio]']&&count($store->history(1))===2,'no ingestor: the agent is told that an audio arrived, never what it says');

// Caption text does not trigger a media download.
$echo=new EchoAgent();$fake=new FakeIngestor('no usada');
[$db,$store,$inbound,$job]=harness($fake,$echo,'hola');
$inbound->processOne($job);
co($fake->calls===0&&$echo->inputs===['hola'],'caption text is used directly');

// Media failure is contained and audited by reason code.
$echo=new EchoAgent();$fake=new FakeIngestor(null,new InvalidArgumentException('bad media'));
[$db,$store,$inbound,$job]=harness($fake,$echo);
$inbound->processOne($job);
co($echo->inputs===['[audio]']&&count($store->history(1))===2,'media that cannot be read is answered as such');
co($db->one('SELECT status FROM '.$db->table('inbox').' WHERE id=?',[(int)$job['id']])['status']==='done','inbox completes after media failure');
$audit=json_encode($db->all('SELECT detail FROM '.$db->table('audit').' WHERE action=?',['media.error']));
co(str_contains((string)$audit,'media_rejected')&&!str_contains((string)$audit,'bad media'),'audit has a reason code only');

// Disabled interpreter inside the production wiring: enabled gate returns null.
$realIngestor=new CloudMediaIngestor(new FakeMediaSource(),new MediaProcessor($on,new DisabledMediaInterpreter()));
co($realIngestor->ingest(['media'=>['id'=>'123456']])===null,'disabled interpreter yields no text');

echo "BCC media: OK\n";
