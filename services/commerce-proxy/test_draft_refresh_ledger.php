<?php
declare(strict_types=1);
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Commerce/DropifyRefreshLedger.php';
use Bakata\Core\Commerce\DropifyRefreshLedger as L;
$n=1797000000;
$dir=sys_get_temp_dir().'/bk-ledger-'.bin2hex(random_bytes(8));
mkdir($dir,0700);
$cases=0;
function ck($ok,$msg){global $cases;if(!$ok)throw new RuntimeException($msg);++$cases;}
function fails(callable $fn):bool {try{$fn();}catch(Throwable $e){return true;}return false;}
$c=[['product_id'=>21,'store_id'=>2,'source_id'=>99,'observed_at'=>null],['product_id'=>26,'store_id'=>2,'source_id'=>314656,'observed_at'=>null]];
try {
 $l=new L($dir);
 ck(fails(fn()=>$l->reserve($n,$c)),'no automatic initialization');
 $l->initialize($n);
 ck(fails(fn()=>$l->initialize($n)),'no reset');
 $r=$l->reserve($n,$c);
 ck($r['decision']==='due'&&count($r['attempts'])===2,'two durable reservations');
 ck((fileperms($dir.'/attempts.json')&0777)===0600,'private file');
 $l=new L($dir);
 ck($l->reserve($n+1,$c)['decision']==='hold_uncertain','restart hold');
 $l->finish($n+1,$r['attempts'][0]['attempt_id'],'succeeded');
 ck($l->reserve($n+2,$c)['decision']==='hold_uncertain','other pending blocks');
 $l->finish($n+2,$r['attempts'][1]['attempt_id'],'failed');
 ck($l->reserve($n+1799,$c)['decision']==='idle','no early retry');
 ck(fails(fn()=>$l->finish($n+3,$r['attempts'][0]['attempt_id'],'failed')),'no double completion');
 ck(fails(fn()=>$l->reserve($n+3,[['product_id'=>99,'store_id'=>2,'source_id'=>99,'observed_at'=>null]])),'scope');
 ck(fails(fn()=>$l->reserve($n-1,$c)),'clock reversal');
 $h=fopen($dir.'/attempts.lock','r+b');flock($h,LOCK_EX);
 ck(fails(fn()=>$l->reserve($n+1800,$c)),'concurrent lock');flock($h,LOCK_UN);fclose($h);
 $r=$l->reserve($n+1800,$c);
 ck(count($r['attempts'])===2,'next cycle');
 $l->finish($n+1801,$r['attempts'][0]['attempt_id'],'uncertain');
 $l->finish($n+1801,$r['attempts'][1]['attempt_id'],'succeeded');
 ck($l->reserve($n+90000,$c)['decision']==='hold_uncertain','uncertainty survives expiry');
 ck(fails(fn()=>$l->finish($n+90000,$r['attempts'][0]['attempt_id'],'succeeded')),'no silent reconciliation');
 file_put_contents($dir.'/attempts.json','invalid');
 ck(fails(fn()=>$l->reserve($n+90000,$c)),'corrupt ledger fails closed');
 unlink($dir.'/attempts.json');
 ck(fails(fn()=>$l->reserve($n+90000,$c)),'missing ledger fails closed');
} finally {
 foreach(glob($dir.'/*') as $f)unlink($f);rmdir($dir);
}
echo 'DROPI_REFRESH_LEDGER_PASS '.$cases.PHP_EOL;
