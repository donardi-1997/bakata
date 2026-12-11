<?php
declare(strict_types=1);
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogSimulation.php';
use Bakata\Core\Intelligence\VisibleCatalogSimulation as S;
$n=0;function ck($x,$m){global $n;if(!$x)throw new RuntimeException($m);++$n;}
function reject($fn){try{$fn();}catch(InvalidArgumentException $e){return true;}return false;}
$in=['price'=>'89900','supplier'=>'35000','shipping'=>'15000','fixed_fee'=>'952','returns'=>'3000','other'=>'2000','ads'=>'12000','fee_pct'=>'4','target_pct'=>'20'];
$r=S::calculate($in);
ck($r['contribution_minor']===1835200,'contribution');
ck($r['margin_bps']===2041&&$r['meets_target'],'margin');
ck($r['variable_minor']===359600&&$r['fixed_minor']===6795200,'costs');
ck($r['break_even_minor']===7100000&&$r['target_price_minor']===9000000,'aligned prices');
ck($r['ad_break_even_minor']===3035200&&$r['ad_target_minor']===1237200,'CPA');
ck(!$r['commercial_authorized'],'no approval');
ck(S::calculate(array_replace($in,['shipping'=>'']))===['state'=>'incomplete','missing'=>['shipping']],'unknown');
ck(S::calculate(array_replace($in,['shipping'=>'0']))['contribution_minor']===3335200,'explicit zero');
$r=S::calculate(array_replace($in,['price'=>'60000']));
ck($r['contribution_minor']<0&&!$r['meets_target']&&$r['ad_target_minor']===null,'loss');
ck(S::calculate(array_replace($in,['price'=>'10000']))['ad_break_even_minor']===null,'no feasible CPA');
$r=S::calculate(array_replace($in,['supplier'=>'10000000']));
ck($r['break_even_minor']===null&&$r['target_price_minor']===null,'price ceiling');
ck(S::calculate(array_replace($in,['price'=>'89900.01','fee_pct'=>'3.29']))['variable_minor']===295772,'exact cent rounding');
foreach([['supplier'=>'-1'],['price'=>'0'],['fee_pct'=>'80','target_pct'=>'20'],['ads'=>'1e3'],['shipping'=>'1.000'],['target_pct'=>'100'],['price'=>'10000000.01'],['other'=>[]],['extra'=>'1']] as $bad) ck(reject(fn()=>S::calculate(array_replace($in,$bad))),'invalid');
echo "VISIBLE_CATALOG_SIMULATION_PASS $n\n";
