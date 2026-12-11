<?php
declare(strict_types=1);
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Commerce/DropifyRefreshPlan.php';
use Bakata\Core\Commerce\DropifyRefreshPlan as P;
$n=1797000000;
function c(int $id,?int $at,int $source=0): array {
    return ['product_id'=>$id,'store_id'=>2,'source_id'=>$source?:$id,'observed_at'=>$at];
}
function a(int $id,int $at,string $state='succeeded'): array {
    return ['store_id'=>2,'source_id'=>$id,'at'=>$at,'state'=>$state];
}
function ck($ok,$msg){if(!$ok)throw new RuntimeException($msg);}
function ids(array $r): array {return array_column($r['products'],'product_id');}
$cases=0;
ck(P::select($n,[],[])['decision']==='idle','empty');++$cases;
ck(ids(P::select($n,[c(21,$n-1799),c(26,$n-1800)],[]))===[26],'interval');++$cases;
ck(ids(P::select($n,[c(30,$n-2000),c(26,null),c(21,$n-3000)],[]))===[26,21],'oldest and cap');++$cases;
ck(ids(P::select($n,[c(26,null),c(21,null)],[]))===[21,26],'deterministic tie');++$cases;
ck(ids(P::select($n,[c(21,null)],[a(21,$n-5,'failed')]))===[],'no quick retry');++$cases;
ck(P::select($n,[c(21,null)],[a(99,$n-5000,'uncertain')])['decision']==='hold_uncertain','uncertain hold');++$cases;
ck(P::select($n,[c(21,null)],[a(99,$n-90000,'reserved')])['decision']==='hold_uncertain','unresolved lease hold');++$cases;
$ledger=[];for($i=0;$i<95;$i++)$ledger[]=a(99,$n-60-$i);
ck(ids(P::select($n,[c(21,null),c(26,null)],$ledger))===[21],'budget partial');++$cases;
$ledger[]=a(99,$n-86400+1,'failed');
ck(P::select($n,[c(21,null)],$ledger)['decision']==='hold_budget','budget cap includes failure');++$cases;
$ledger[95]=a(99,$n-86400);
ck(ids(P::select($n,[c(21,null)],$ledger))===[21],'rolling boundary');++$cases;
foreach([
 [[c(21,null),c(22,null,21)],[]],
 [[c(21,null),c(21,null,22)],[]],
 [[c(21,$n+1)],[]],
 [[['product_id'=>21,'store_id'=>2,'source_id'=>21]],[]],
 [[c(21,null)],[a(21,$n+1)]],
 [[c(21,null)],[a(21,$n,'bad')]],
 [[c(21,null)],[['store_id'=>0,'source_id'=>21,'at'=>$n,'state'=>'failed']]],
] as [$cs,$as]){
    $failed=false;try{P::select($n,$cs,$as);}catch(InvalidArgumentException $e){$failed=true;}
    ck($failed,'invalid input rejected');++$cases;
}
echo 'DROPI_REFRESH_PLAN_PASS '.$cases.PHP_EOL;
