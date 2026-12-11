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
$status=['schema'=>'bakata-scheduler-status-v1','decision'=>'policy-hold','unknown_hooks'=>2,'review_required_hooks'=>1];

// Composition: A1 schema shape, unknown is never zero.
$document=ActionSchedulerSnapshot::compose(['all'=>6,'pending'=>2,'failed'=>1,'past_due'=>1,'last_execution'=>1699995600],null,1700000000);
co($document['schema']==='bakata-action-scheduler-v1','schema');
co($document['generated_at']===1700000000&&$document['captured']===1700000000,'generated_at equals captured');
co($document['total']===6&&$document['pending']===2&&$document['past_due']===1&&$document['failed']===1,'counts');
co($document['runner']==='unknown'&&$document['policy_hold']===null,'runner unknown without evidence');
co($document['last_execution']===1699995600,'last execution epoch');
co(ActionSchedulerSnapshot::compose(['all'=>'6','pending'=>-1],null,1700000000)['total']===null,'invalid counts become unknown');
co(ActionSchedulerSnapshot::compose([],null,1700000000)['last_execution']===null,'invalid timestamp becomes null');

// Runner: only fresh, known evidence is reported; never invented.
co(ActionSchedulerSnapshot::runner($status,1700000000)===['runner'=>'unknown','policy_hold'=>null,'policy_hold_exact'=>false],'no timestamp means unknown');
$hold=ActionSchedulerSnapshot::runner(['status'=>$status,'observed_at'=>1700000000-10],1700000000);
co($hold===['runner'=>'active','policy_hold'=>3,'policy_hold_exact'=>false],'fresh policy hold counts held hooks as a lower bound');
co($hold['policy_hold_exact']===false,'a hook-based hold is never marked exact');
co(ActionSchedulerSnapshot::runner(['status'=>['schema'=>'bakata-scheduler-status-v1','decision'=>'maintenance'],'observed_at'=>1700000000],1700000000)===['runner'=>'active','policy_hold'=>0,'policy_hold_exact'=>true],'fresh maintenance has an exact zero hold');
co(ActionSchedulerSnapshot::runner(['status'=>['schema'=>'bakata-scheduler-status-v1','decision'=>'error'],'observed_at'=>1700000000],1700000000)===['runner'=>'active','policy_hold'=>null,'policy_hold_exact'=>false],'error does not claim a hold');
co(ActionSchedulerSnapshot::runner(['status'=>$status,'observed_at'=>1700000000-901],1700000000)===['runner'=>'unknown','policy_hold'=>null,'policy_hold_exact'=>false],'stale evidence');
co(ActionSchedulerSnapshot::runner(['status'=>$status,'observed_at'=>1700000000+301],1700000000)['runner']==='unknown','future evidence');
co(ActionSchedulerSnapshot::runner(['schema'=>'other','decision'=>'policy-hold'],1700000000)['runner']==='unknown','wrong schema');
co(ActionSchedulerSnapshot::runner(['schema'=>'bakata-scheduler-status-v1','decision'=>'invented'],1700000000)['runner']==='unknown','unknown decision');
co(ActionSchedulerSnapshot::runner(['schema'=>'bakata-scheduler-status-v1','decision'=>'policy-hold'],1700000000)['policy_hold']===null,'hold without a count is unknown');
co(!in_array('disabled',array_map(static fn($input)=>ActionSchedulerSnapshot::runner($input,1700000000)['runner'],[null,['status'=>$status,'observed_at'=>1700000000]]),true),'disabled is never invented');

// Reader: empty queue.
schema();
$reader=new ActionSchedulerReader($GLOBALS['db'],$clock);
$empty=$reader->capture();
co($empty['exit']===0&&$empty['document']['total']===0&&$empty['document']['pending']===0
    &&$empty['document']['past_due']===0&&$empty['document']['failed']===0&&$empty['document']['last_execution']===null,'empty queue');
co($empty['document']['captured']===1700000000,'captured timestamp');

// Reader: past due, failures and a last attempt; sensitive columns never leak.
action('pending','2023-11-14 20:00:00',null,'secret_hook','secret-args');
action('pending','2023-11-15 20:00:00');
action('in-progress','2023-11-14 19:00:00','2023-11-14 21:00:00');
action('failed','2023-11-14 18:00:00','2023-11-14 20:30:00');
action('complete','2023-11-13 18:00:00','2023-11-13 18:05:00');
action('canceled','2023-11-13 17:00:00');
$captured=$reader->capture();
co($captured['document']['total']===6,'total counts every observed row');
co($captured['document']['pending']===2,'pending count');
co($captured['document']['past_due']===1,'past due count');
co($captured['document']['failed']===1,'failed count');
co($captured['document']['last_execution']===strtotime('2023-11-14 21:00:00 UTC'),'latest attempt epoch');
$json=json_encode($captured['document']);
foreach(['secret_hook','secret-args'] as $sensitive)co(!str_contains($json,$sensitive),'no sensitive value: '.$sensitive);
foreach(['"hook"','"args"','"logs"'] as $field)co(!str_contains($json,$field),'no sensitive field: '.$field);

// Runner evidence is merged without touching the database.
$withRunner=$reader->capture(json_encode(['status'=>$status,'observed_at'=>1700000000]));
co($withRunner['document']['runner']==='active'&&$withRunner['document']['policy_hold']===3,'runner merged');
co($reader->capture('not json')['document']['runner']==='unknown','invalid runner JSON is unknown');

// Unavailable database yields nulls and exit 3, never fake zeros.
$missing=new ActionSchedulerReader(PdoDb::memory(),$clock);
$unavailable=$missing->capture(json_encode(['status'=>['schema'=>'bakata-scheduler-status-v1','decision'=>'maintenance'],'observed_at'=>1700000000]));
co($unavailable['exit']===3,'missing table signals unavailability');
co($unavailable['document']['total']===null&&$unavailable['document']['pending']===null&&$unavailable['document']['failed']===null,'counts are unknown, not zero');
co($unavailable['document']['runner']==='active','runner evidence survives a database failure');

// Deterministic for the same inputs.
co($reader->capture()===$reader->capture(),'deterministic capture');

echo "BCC action scheduler: OK\n";
