<?php
declare(strict_types=1);
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Intelligence/VisibleTrendRadar.php';
use Bakata\Core\Intelligence\VisibleTrendRadar as T;
$row=['identity'=>str_repeat('a',64),'digest'=>str_repeat('b',64),'observed_at'=>'2026-12-11T15:00:00.000Z'];
$in=T::blank();
foreach (['US','ES','CO'] as $i=>$country) $in['markets'][$country]=['status'=>'reviewed','date'=>'2026-12-11','queries'=>'q1,q2,q3','evidence'=>'sample-'.$country,'ads'=>'ad-'.$i.'|group-'.$i.'|2026-09-01|1|1|receipt-'.$i];
$in['local_sellers']=['status'=>'reviewed','date'=>'2026-12-11','sources'=>'source1,source2','evidence'=>'local-sample','sellers'=>'seller1'];
$p=T::packet($row,$in,'2026-12-11');
if (($argv[1]??'')==='fixture') {echo json_encode($p,JSON_THROW_ON_ERROR);exit;}
$n=0;function ck($b,$m){global $n;if(!$b)throw new RuntimeException($m);++$n;}
ck(count($p['evidence']['markets'])===3,'market count');
ck($p['evidence']['markets'][0]['ads'][0]['active']===true,'boolean');
ck($p['evidence']['product_ref']===$row['identity']&&!$p['dispatch_authorized'],'binding');
ck(T::packet($row,T::blank(),'2026-12-11')['evidence']['local_sellers']===null,'missing');
foreach (['duplicate','future','bad-flag','omitted','unavailable','bad-ref'] as $case) {
 $v=$in;
 switch($case){
 case 'duplicate': $v['markets']['US']['ads'].="\n".$v['markets']['US']['ads'];break;
 case 'future': $v['markets']['US']['date']='2026-12-12';break;
 case 'bad-flag': $v['markets']['US']['ads']='a|b|2026-09-01|yes|1|c';break;
 case 'omitted': $v['markets']['US']['status']='omit';break;
 case 'unavailable': $v['local_sellers']['status']='unavailable';break;
 case 'bad-ref': $v['markets']['US']['queries']='q1,q1';break;
 }
 try {T::packet($row,$v,'2026-12-11');throw new RuntimeException('Accepted '.$case);}catch(InvalidArgumentException){ck(true,$case);}
}
echo "VISIBLE_TREND_RADAR_PASS $n\n";
