<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Observability/ActionScheduler.php';
use Bakata\Core\Observability\{ActionSchedulerReader,ActionSchedulerSnapshot};
use Bakata\Core\WhatsApp\{FixedClock,PdoDb};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC action scheduler: '.$label);}
function schema(): void
{
    $GLOBALS['db']->exec('CREATE TABLE '.$GLOBALS['db']->table('actionscheduler_actions').' (id INTEGER PRIMARY KEY AUTOINCREMENT,'
        .' hook TEXT, status TEXT, scheduled_date_gmt TEXT, last_attempt_gmt TEXT, args TEXT)');
}
function action(string $status,string $scheduled,?string $attempt=null,string $hook='hook',string $args='args'): void
{
    $GLOBALS['db']->insert('actionscheduler_actions',['hook'=>$hook,'status'=>$status,
        'scheduled_date_gmt'=>$scheduled,'last_attempt_gmt'=>$attempt,'args'=>$args]);
}
$GLOBALS['db']=PdoDb::memory();
$clock=new FixedClock(1700000000); // 2023-11-14T22:13:20Z

// Composition semantics: unknown is never zero.
co(ActionSchedulerSnapshot::total(0,0,0)===0,'empty total');
co(ActionSchedulerSnapshot::total(2,1,1)===4,'total adds non-terminal states');
co(ActionSchedulerSnapshot::total(null,1,1)===null,'null component makes total unknown');
$document=ActionSchedulerSnapshot::compose(['pending'=>2,'in_progress'=>1,'failed'=>1,'past_due'=>1,'last_execution'=>'2023-11-14T21:00:00Z'],null,1700000000);
co($document['schema']==='bakata-action-scheduler-v1'&&$document['total']===4&&$document['past_due']===1,'composed document');
co($document['runner']==='unknown'&&$document['policy_hold']===null,'runner unknown without evidence');
co($document['last_execution']==='2023-11-14T21:00:00Z','last execution');
co(ActionSchedulerSnapshot::compose(['pending'=>'2','failed'=>-1],null,1700000000)['total']===null,'invalid counts become unknown');
co(ActionSchedulerSnapshot::compose([],null,1700000000)['last_execution']===null,'invalid timestamp becomes null');

// Runner status: only fresh, known evidence is reported.
$status=['schema'=>'bakata-scheduler-status-v1','decision'=>'policy-hold'];
co(ActionSchedulerSnapshot::runner($status,1700000000)===['runner'=>'unknown','policy_hold'=>null],'no timestamp means unknown');
co(ActionSchedulerSnapshot::runner(['status'=>$status,'observed_at'=>1700000000-10],1700000000)===['runner'=>'policy_hold','policy_hold'=>true],'fresh policy hold');
co(ActionSchedulerSnapshot::runner(['status'=>['schema'=>'bakata-scheduler-status-v1','decision'=>'maintenance'],'observed_at'=>1700000000],1700000000)===['runner'=>'active','policy_hold'=>false],'fresh maintenance');
co(ActionSchedulerSnapshot::runner(['status'=>['schema'=>'bakata-scheduler-status-v1','decision'=>'error'],'observed_at'=>1700000000],1700000000)===['runner'=>'error','policy_hold'=>null],'error does not claim a hold');
co(ActionSchedulerSnapshot::runner(['status'=>$status,'observed_at'=>1700000000-601],1700000000)===['runner'=>'stale','policy_hold'=>null],'stale evidence');
co(ActionSchedulerSnapshot::runner(['status'=>$status,'observed_at'=>1700000000+301],1700000000)['runner']==='stale','future evidence is stale');
co(ActionSchedulerSnapshot::runner(['schema'=>'other','decision'=>'policy-hold'],1700000000)['runner']==='unknown','wrong schema');
co(ActionSchedulerSnapshot::runner(['schema'=>'bakata-scheduler-status-v1','decision'=>'invented'],1700000000)['runner']==='unknown','unknown decision');

// Reader: empty queue.
schema();
$reader=new ActionSchedulerReader($GLOBALS['db'],$clock);
$empty=$reader->capture();
co($empty['exit']===0&&$empty['document']['pending']===0&&$empty['document']['past_due']===0
    &&$empty['document']['failed']===0&&$empty['document']['total']===0&&$empty['document']['last_execution']===null,'empty queue');
co($empty['document']['captured']===1700000000,'captured timestamp');

// Reader: past due, failures and a last attempt; sensitive columns never leak.
action('pending','2023-11-14 20:00:00',null,'secret_hook','secret-args');
action('pending','2023-11-15 20:00:00');
action('in-progress','2023-11-14 19:00:00','2023-11-14 21:00:00');
action('failed','2023-11-14 18:00:00','2023-11-14 20:30:00');
action('complete','2023-11-13 18:00:00','2023-11-13 18:05:00');
action('canceled','2023-11-13 17:00:00');
$captured=$reader->capture();
co($captured['document']['pending']===2,'pending count');
co($captured['document']['past_due']===1,'past due count');
co($captured['document']['failed']===1,'failed count');
co($captured['document']['total']===4,'total is non-terminal only');
co($captured['document']['last_execution']==='2023-11-14T21:00:00Z','latest attempt');
$json=json_encode($captured['document']);
foreach(['secret_hook','secret-args','hook','args'] as $sensitive)co(!str_contains($json,'"'.$sensitive.'"'),'no sensitive field: '.$sensitive);

// Reader: runner evidence is merged without touching the database.
$withRunner=$reader->capture(json_encode(['status'=>['schema'=>'bakata-scheduler-status-v1','decision'=>'policy-hold'],'observed_at'=>1700000000]));
co($withRunner['document']['runner']==='policy_hold'&&$withRunner['document']['policy_hold']===true,'runner merged');
co($reader->capture('not json')['document']['runner']==='unknown','invalid runner JSON is unknown');

// Reader: unavailable database yields nulls and exit 3, never fake zeros.
$missing=new ActionSchedulerReader(PdoDb::memory(),$clock);
$unavailable=$missing->capture(json_encode(['status'=>['schema'=>'bakata-scheduler-status-v1','decision'=>'maintenance'],'observed_at'=>1700000000]));
co($unavailable['exit']===3,'missing table signals unavailability');
co($unavailable['document']['pending']===null&&$unavailable['document']['failed']===null&&$unavailable['document']['total']===null,'counts are unknown, not zero');
co($unavailable['document']['runner']==='active','runner evidence survives a database failure');

// Deterministic for the same inputs.
co($reader->capture()===$reader->capture(),'deterministic capture');

echo "BCC action scheduler: OK\n";
