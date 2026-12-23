<?php
declare(strict_types=1);
/**
 * Opt-in multi-process stress test of the BCC queue worker against a REAL MariaDB/MySQL server.
 * Not part of the CI loop (it needs a database server and real processes; unit suites use SQLite).
 *
 *   BCC_STRESS_PASS=... [BCC_STRESS_HOST=127.0.0.1 BCC_STRESS_PORT=33306 BCC_STRESS_USER=root]
 *   [BCC_STRESS_PHP_ARGS="-d extension=pdo_mysql ..."] php scripts/bcc-mariadb-stress.php
 *
 * It creates (and drops) its own throw-away schema and checks, with 8 concurrent worker processes:
 *  1. every outbox row is sent at most once and the daily cap is exact (never exceeded, fully used);
 *  2. passes holding the worker lease never overlap in time;
 *  3. an erasure racing inbox processing never leaves a message whose inbox row was erased (orphan).
 */
$src=__DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/';
foreach(['Config','Meta','Store','Policy','Outbox','Commerce','Automation','Inbound','Operator','Worker'] as $f)require_once $src.$f.'.php';
use Bakata\Core\WhatsApp\{BudgetGuard,CircuitBreaker,Config,Dispatcher,InboundProcessor,Migrator,PdoDb,Policy,Privacy,Sender,SendResult,Store,SystemClock,Worker};

const CAP=120;
const JOBS=200;
const WORKERS=8;
const X_EVENTS=60;
const Y_EVENTS=60;

function env(string $k,string $d=''):string{$v=getenv($k);return $v===false||$v===''?$d:$v;}
function dsn(?string $db): string { return 'mysql:host='.env('BCC_STRESS_HOST','127.0.0.1').';port='.env('BCC_STRESS_PORT','33306').($db!==null?';dbname='.$db:'').';charset=utf8mb4'; }
function pdo(?string $db): \PDO { return new \PDO(dsn($db),env('BCC_STRESS_USER','root'),env('BCC_STRESS_PASS'),[\PDO::ATTR_ERRMODE=>\PDO::ERRMODE_EXCEPTION,\PDO::ATTR_DEFAULT_FETCH_MODE=>\PDO::FETCH_ASSOC]); }
function config(): Config
{
    return new Config(['attention_window'=>'always','daily_message_cap'=>CAP,'monthly_budget_minor'=>100000000],
        static fn(string $n):?string=>$n==='HASH_KEY'?'stress-hash-key':null);
}

final class RecordingSender implements Sender
{
    public function __construct(private \PDO $raw) {}
    public function send(array $job,array $contact): SendResult
    {
        $t0=microtime(true);
        usleep(random_int(2000,15000)); // widen the race windows
        $this->raw->prepare('INSERT INTO stress_sent (job_id,pid,t_start,t_end) VALUES (?,?,?,?)')->execute([(int)$job['id'],getmypid(),$t0,microtime(true)]);
        return new SendResult('wamid.stress.'.$job['id'],null,null);
    }
}

// ---------------------------------------------------------------- worker / eraser child processes
if(in_array($argv[1]??'',['worker','eraser','feeder'],true)){
    $role=$argv[1];$dbName=$argv[2];$stats=['role'=>$role,'pid'=>getmypid(),'passes'=>0,'skipped'=>0,'inbox'=>0,'inbox_failed'=>0,'sent'=>0,'deferred'=>0,'errors'=>[]];
    $raw=pdo($dbName);$db=new PdoDb(pdo($dbName));$clock=new SystemClock();$config=config();
    $store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);$inbound=new InboundProcessor($store,$config,$policy);
    $deadline=microtime(true)+(float)($argv[3]??25);
    if($role==='feeder'){
        // Keeps writing webhook events for the contact being erased, so erasures race live processing.
        $n=0;$feedEnd=microtime(true)+12;
        while(microtime(true)<$feedEnd){$n++;$inbound->accept(['kind'=>'message','key'=>"m:x:f$n",'wamid'=>"w.x.f$n",'bsuid'=>'CO.stressx','phone'=>null,'type'=>'text','text'=>"feed $n",'timestamp'=>time()]);usleep(random_int(2000,12000));}
        echo json_encode($stats+['fed'=>$n]),PHP_EOL;exit(0);
    }
    if($role==='eraser'){
        $privacy=new Privacy($store,$config);$erased=0;$deadlocks=0;
        while(microtime(true)<$deadline){
            usleep(random_int(0,20000));
            $row=$db->one('SELECT id FROM '.$db->table('contacts').' WHERE bsuid=?',['CO.stressx']);
            if($row===null)continue;
            for($try=0;$try<5;$try++){
                try{$privacy->eraseContact((int)$row['id'],'stress');$erased++;break;}
                catch(\Throwable $e){if(str_contains($e->getMessage(),'Deadlock')||str_contains($e->getMessage(),'1213')){$deadlocks++;usleep(random_int(1000,10000));continue;}$stats['errors'][]=substr($e->getMessage(),0,160);break;}
            }
        }
        echo json_encode($stats+['erased'=>$erased,'erase_deadlocks'=>$deadlocks]),PHP_EOL;exit(0);
    }
    $dispatcher=new Dispatcher($store,$policy,$config,$clock,new RecordingSender($raw),new CircuitBreaker($store,$config,$clock),new BudgetGuard($store,$config));
    $worker=new Worker($store,$inbound,$dispatcher,$clock);
    $idle=0;
    while(microtime(true)<$deadline&&$idle<6){
        $start=microtime(true);
        try{$r=$worker->run(20);}catch(\Throwable $e){$stats['errors'][]=substr($e->getMessage(),0,160);usleep(20000);continue;}
        $end=microtime(true);
        if(isset($r['skipped'])){$stats['skipped']++;usleep(random_int(5000,30000));continue;}
        $stats['passes']++;
        $raw->prepare('INSERT INTO stress_passes (pid,t_start,t_end) VALUES (?,?,?)')->execute([getmypid(),$start,$end]);
        $stats['inbox']+=(int)$r['inbox'];$stats['inbox_failed']+=(int)$r['inbox_failed'];
        $stats['sent']+=(int)($r['outbox']['sent']??0);$stats['deferred']+=(int)($r['outbox']['deferred']??0);
        $worked=(int)$r['inbox']+(int)$r['inbox_failed']+(int)($r['outbox']['sent']??0);
        $idle=$worked===0?$idle+1:0;
        usleep(random_int(1000,10000));
    }
    echo json_encode($stats),PHP_EOL;exit(0);
}

// ---------------------------------------------------------------- coordinator
if(env('BCC_STRESS_PASS')===''){fwrite(STDERR,"Set BCC_STRESS_PASS (and optionally BCC_STRESS_HOST/PORT/USER).\n");exit(2);}
$dbName='bcc_stress_'.getmypid().'_'.bin2hex(random_bytes(3));
$root=pdo(null);$root->exec("CREATE DATABASE `$dbName` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci");
register_shutdown_function(static function() use ($root,$dbName):void{ try{$root->exec("DROP DATABASE IF EXISTS `$dbName`");}catch(\Throwable){} });
$raw=pdo($dbName);$db=new PdoDb(pdo($dbName));(new Migrator($db))->migrate();
$raw->exec('CREATE TABLE stress_sent (id INT AUTO_INCREMENT PRIMARY KEY, job_id INT NOT NULL, pid INT NOT NULL, t_start DOUBLE NOT NULL, t_end DOUBLE NOT NULL) ENGINE=InnoDB');
$raw->exec('CREATE TABLE stress_passes (id INT AUTO_INCREMENT PRIMARY KEY, pid INT NOT NULL, t_start DOUBLE NOT NULL, t_end DOUBLE NOT NULL) ENGINE=InnoDB');
$clock=new SystemClock();$config=config();$store=new Store($db,$clock,$config);$policy=new Policy($store,$config,$clock);$inbound=new InboundProcessor($store,$config,$policy);

// Seed: JOBS due outbox rows, X_EVENTS messages for the contact that gets erased, Y_EVENTS for a control contact.
$tpl=['messaging_product'=>'whatsapp','type'=>'template'];
for($i=1;$i<=JOBS;$i++){$c=$store->contact('CO.stressjob'.$i,null);$store->enqueue('stress:job:'.$i,(int)$c['id'],'utility','template',$tpl,'stress');}
$store->contact('CO.stressx',null);$store->contact('CO.stressy',null);
foreach(['x'=>X_EVENTS,'y'=>Y_EVENTS] as $who=>$n)for($i=1;$i<=$n;$i++)
    $inbound->accept(['kind'=>'message','key'=>"m:$who:$i",'wamid'=>"w.$who.$i",'bsuid'=>'CO.stress'.$who,'phone'=>null,'type'=>'text','text'=>"hola $who $i",'timestamp'=>time()]);

$php=array_merge([PHP_BINARY],array_values(array_filter(explode(' ',env('BCC_STRESS_PHP_ARGS')))));
$spawn=static function(string $role) use ($php,$dbName):array{
    $p=proc_open([...$php,__FILE__,$role,$dbName,'25'],[1=>['pipe','w'],2=>['pipe','w']],$pipes);
    return [$p,$pipes];
};
$children=[];for($i=0;$i<WORKERS;$i++)$children[]=$spawn('worker');$children[]=$spawn('eraser');$children[]=$spawn('feeder');
$reports=[];
foreach($children as [$p,$pipes]){$out=stream_get_contents($pipes[1]);$err=stream_get_contents($pipes[2]);proc_close($p);
    $line=trim(strrchr("\n".trim($out),"\n")?:'');$reports[]=json_decode($line,true)??['role'=>'?','errors'=>['unparseable: '.substr($out.$err,0,200)]];}

$fail=[];$note=[];
// 1. exactly-once sends and an exact daily cap
$dup=$raw->query('SELECT job_id,COUNT(*) n FROM stress_sent GROUP BY job_id HAVING n>1')->fetchAll();
$sentTotal=(int)$raw->query('SELECT COUNT(*) n FROM stress_sent')->fetch()['n'];
$sentRows=(int)$raw->query("SELECT COUNT(*) n FROM wp_bcc_outbox WHERE status='sent'")->fetch()['n'];
$stuck=(int)$raw->query("SELECT COUNT(*) n FROM wp_bcc_outbox WHERE status IN ('sending','ambiguous','retry','failed')")->fetch()['n'];
$counter=(int)($raw->query("SELECT n FROM wp_bcc_counters WHERE k='sent:day'")->fetch()['n']??-1);
if($dup!==[])$fail[]='duplicate sends: '.json_encode($dup);
if($sentTotal!==CAP)$fail[]="cap not exact: $sentTotal messages left the building, cap is ".CAP;
if($sentRows!==$sentTotal)$fail[]="rows marked sent ($sentRows) differ from messages sent ($sentTotal)";
if($stuck!==0)$fail[]="$stuck outbox rows stuck in sending/ambiguous/retry/failed";
if($counter!==CAP)$fail[]="cap counter is $counter, expected ".CAP;
$note[]="sent=$sentTotal cap=".CAP." counter=$counter queued_left=".(int)$raw->query("SELECT COUNT(*) n FROM wp_bcc_outbox WHERE status='queued'")->fetch()['n'];
// 2. lease passes never overlap
$sends=$raw->query('SELECT pid,t_start,t_end FROM stress_sent ORDER BY t_start')->fetchAll();$overlaps=0;$passes=$raw->query('SELECT id FROM stress_passes')->fetchAll();
// Only one pass owns the lease at a time, so network calls of different processes can never overlap in time.
for($i=1;$i<count($sends);$i++)if((float)$sends[$i]['t_start']<(float)$sends[$i-1]['t_end']&&$sends[$i]['pid']!==$sends[$i-1]['pid'])$overlaps++;
if($overlaps!==0)$fail[]="$overlaps overlapping send calls from different workers (lease exclusion broken)";
$note[]='passes='.count($passes).' skipped='.array_sum(array_column($reports,'skipped'));
// 3. no orphan messages (a message whose inbox row was erased) and the control contact is fully processed
$orphans=0;
foreach($raw->query("SELECT wamid FROM wp_bcc_messages WHERE wamid LIKE 'w.x.%'")->fetchAll() as $m){
    $c=$raw->prepare('SELECT COUNT(*) n FROM wp_bcc_inbox WHERE payload LIKE ?');$c->execute(['%"wamid":"'.$m['wamid'].'"%']);
    if((int)$c->fetch()['n']===0)$orphans++;
}
if($orphans!==0)$fail[]="$orphans orphan messages: effects persisted after their inbox row was erased";
$y=(int)$raw->query("SELECT COUNT(*) n FROM wp_bcc_messages WHERE wamid LIKE 'w.y.%'")->fetch()['n'];
if($y!==Y_EVENTS)$fail[]="control contact has $y of ".Y_EVENTS.' messages';
$deadInbox=(int)$raw->query("SELECT COUNT(*) n FROM wp_bcc_inbox WHERE status='dead'")->fetch()['n'];
if($deadInbox!==0)$fail[]="$deadInbox inbox rows ended dead";
$note[]='fed='.array_sum(array_column($reports,'fed')).' erasures='.array_sum(array_column($reports,'erased')).' erase_deadlocks='.array_sum(array_column($reports,'erase_deadlocks')).' inbox_failed='.array_sum(array_column($reports,'inbox_failed'));
$errors=array_merge(...array_map(static fn($r)=>$r['errors']??[],$reports));
if($errors!==[])$fail[]='process errors: '.json_encode(array_slice(array_unique($errors),0,5));

echo implode(PHP_EOL,$note),PHP_EOL;
if($fail!==[]){echo 'FAILED:',PHP_EOL,'- '.implode(PHP_EOL.'- ',$fail),PHP_EOL;exit(1);}
echo "BCC MariaDB stress passed: ".WORKERS." workers, exactly-once sends, exact cap, exclusive passes, no orphans.\n";
