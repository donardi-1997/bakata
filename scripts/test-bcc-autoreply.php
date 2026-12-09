<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Meta.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Inbound.php';
use Bakata\Core\WhatsApp\{Agent,AgentProvider,Config,FixedClock,InboundProcessor,Migrator,PdoDb,Policy,RuleBasedAgent,Store};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC autoreply: '.$label);}

final class CountingAgent implements AgentProvider
{
    public int $calls=0;
    public function __construct(private string $text='Respuesta de prueba',private ?\Throwable $error=null){}
    public function answer(array $context,string $input,array $facts):array
    {
        $this->calls++;
        if($this->error!==null)throw $this->error;
        return ['text'=>$this->text,'tool'=>null];
    }
}

function harness(array $settings=[],?AgentProvider $provider=null,string $text='hola',string $wamid='wamid.1'): array
{
    $db=PdoDb::memory();$clock=new FixedClock(1700000000);
    $config=new Config($settings,static fn(string $n):?string=>$n==='HASH_KEY'?'autoreply-key':null);
    (new Migrator($db))->migrate();
    $store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);
    $provider??=new CountingAgent();
    $inbound=new InboundProcessor($store,$config,$policy,new Agent($provider,$config,$store));
    $event=['kind'=>'message','key'=>'msg:'.$wamid,'wamid'=>$wamid,'bsuid'=>'CO.user','phone'=>'573001112233','type'=>'text','text'=>$text];
    $inbound->accept($event);
    $job=$store->claim('inbox')[0];
    return [$db,$store,$policy,$inbound,$job];
}

// Default: the agent answer is persisted as a suggested draft, never queued.
[$db,$store,$policy,$inbound,$job]=harness();
$inbound->processOne($job);
co(count($store->history(1))===2,'inbound plus suggested draft');
$draft=$store->history(1)[1];
co($draft['direction']==='out'&&$draft['status']==='suggested'&&$draft['author']==='agent','draft is outbound and suggested');
co((int)$db->one('SELECT COUNT(*) n FROM '.$db->table('outbox'))['n']===0,'no outbox intent by default');
$inbound->processOne($job);
co(count($store->history(1))===2,'reprocessing does not duplicate the draft');

// Explicit opt-in: one idempotent service intent, still subject to all send gates.
[$db,$store,$policy,$inbound,$job]=harness(['auto_reply'=>true]);
$inbound->processOne($job);$inbound->processOne($job);
$outbox=$db->all('SELECT * FROM '.$db->table('outbox'));
co(count($outbox)===1,'one idempotent outbox intent');
co($outbox[0]['purpose']==='service'&&$outbox[0]['status']==='queued'&&$outbox[0]['kind']==='text','queued service text');
co(str_starts_with((string)$outbox[0]['intent_key'],'reply:'),'stable reply key');
$payload=json_decode((string)$outbox[0]['payload'],true);
co(($payload['text']['body']??'')==='Respuesta de prueba'&&!str_contains(json_encode($payload),'573001112233'),'payload has text only, no phone');

// Human mode and full suppression disable the agent entirely.
[$db,$store,$policy,$inbound,$job]=harness();
$conversation=$store->conversation(1);$store->setMode((int)$conversation['id'],'human',null,'test');
$inbound->processOne($job);
co(count($store->history(1))===1,'human mode gets no draft');
[$db,$store,$policy,$inbound,$job]=harness();
$store->contact('CO.user','573001112233');
$policy->suppress(1,'all','user_request');
$inbound->processOne($job);
co(count($store->history(1))===1,'suppressed contact gets no draft');

// STOP is handled by policy before any AI answer.
[$db,$store,$policy,$inbound,$job]=harness([],null,' STOP ');
$inbound->processOne($job);
co(count($store->history(1))===1&&$policy->isSuppressed($store->contactById(1),'marketing'),'STOP suppresses and gets no AI reply');

// Provider failure is contained: inbox completes and the reason is audited.
[$db,$store,$policy,$inbound,$job]=harness([],new CountingAgent('x',new RuntimeException('provider down')));
$inbound->processOne($job);
co(count($store->history(1))===1,'failed provider leaves no draft');
co($db->one('SELECT status FROM '.$db->table('inbox').' WHERE id=?',[(int)$job['id']])['status']==='done','inbox job completes after a contained failure');
$audit=json_encode($db->all('SELECT detail FROM '.$db->table('audit').' WHERE action=?',['agent.error']));
co(str_contains((string)$audit,'provider_error')&&!str_contains((string)$audit,'provider down'),'audit stores a reason code only');

// Bounded output.
[$db,$store,$policy,$inbound,$job]=harness([],new CountingAgent(str_repeat('z',3000)));
$inbound->processOne($job);
co(mb_strlen((string)$store->history(1)[1]['body'])===2000,'draft is bounded to 2000 characters');

echo "BCC autoreply: OK\n";
