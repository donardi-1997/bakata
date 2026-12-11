<?php
declare(strict_types=1);
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogResearch.php';
use Bakata\Core\Intelligence\VisibleCatalogResearch as R;
$n=0;function ck($x,$m){global $n;if(!$x)throw new RuntimeException($m);++$n;}
function row($i){return ['identity'=>hash('sha256','id'.$i),'digest'=>hash('sha256','payload'.$i),'observed_at'=>'2026-12-11T15:00:00.000Z'];}
function keyFor($r){return hash('sha256',json_encode(['observed-research-intent-v1',$r['identity'],$r['observed_at'],$r['payload_sha256']],JSON_THROW_ON_ERROR));}
$rows=[];for($i=0;$i<50;$i++)$rows[]=row($i);
$reqCalls=[];$attCalls=[];
$req=function($chunk)use(&$reqCalls){$reqCalls[]=count($chunk);$out=[];foreach($chunk as $i=>$r){if($i%5===0)continue;$out[$r['identity']]=['request_id'=>keyFor($r),'state'=>'pending_integration'];}return $out;};
$att=function($ids)use(&$attCalls){$attCalls[]=count($ids);$out=[];foreach($ids as $i=>$id){if($i%4===0)continue;$out[$id]=['request_id'=>$id,'state'=>['pending','reserved','completed','uncertain'][$i%4]];}return $out;};
$r=R::queue($rows,$req,$att);
ck($reqCalls===[20,20,10]&&$attCalls===[16,16,8],'bounded lookups');
ck(count($r['rows'])===50&&array_sum($r['counts'])===50,'population');
ck($r['counts']===['not_requested'=>10,'pending'=>10,'reserved'=>10,'completed'=>10,'uncertain'=>10,'unavailable'=>0],'states');
ck(!$r['commercial_authorized']&&!$r['dispatch_authorized'],'scope');
$fail=static fn($x)=>throw new RuntimeException('db unavailable');
$r=R::queue($rows,$fail,$att);ck($r['counts']['unavailable']===50&&$r['counts']['not_requested']===0,'unknown not zero');
$r=R::queue([row(1)],static fn($x)=>[$x[0]['identity']=>['request_id'=>str_repeat('a',64),'state'=>'pending_integration']],$att);
ck($r['counts']['unavailable']===1,'bad request binding');
$r=R::queue([row(1)],static fn($x)=>[],static fn($x)=>throw new RuntimeException('unexpected'));ck($r['counts']['not_requested']===1,'empty avoids attempts read');
$r=R::queue([],$fail,$fail);ck($r['rows']===[]&&array_sum($r['counts'])===0,'empty');
foreach ([[$rows[0],$rows[0]],array_merge($rows,[row(50)]),[['identity'=>'x']]] as $bad) {
 try {R::queue($bad,$req,$att);throw new RuntimeException('accepted invalid shortlist');}catch(InvalidArgumentException){ck(true,'invalid scope');}
}
$guide=R::guide();ck(count($guide)===4&&count(array_unique(array_column($guide,'url')))===4,'fixed sources');
foreach($guide as $s)ck($s['mode']==='manual'&&parse_url($s['url'],PHP_URL_SCHEME)==='https','manual HTTPS');
echo "VISIBLE_CATALOG_RESEARCH_PASS $n\n";
