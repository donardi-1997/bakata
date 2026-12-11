<?php
declare(strict_types=1);
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Intelligence/TrendRadarPublishedView.php';
use Bakata\Core\Intelligence\TrendRadarPublishedView as T;
$n=0;function ck($x,$m){global $n;if(!$x)throw new RuntimeException($m);++$n;}
$now=strtotime('2026-12-11T18:00:00Z');$id=str_repeat('a',64);
$e=['identity'=>$id,'observed_at'=>'2026-12-11T15:00:00.000Z','digest'=>str_repeat('b',64),'packet_sha256'=>str_repeat('c',64),'review_date'=>'2026-12-11','state'=>'priority-for-research','foreign_markets'=>['ES','US'],'foreign_groups'=>2,'local_ads'=>1,'local_sellers'=>1];
$v=['schema'=>'bakata-trend-radar-view-v1','as_of'=>$now,'selected'=>[$id,str_repeat('d',64)],'entries'=>[$e],'coverage_verified'=>false,'evidence_authenticated'=>false,'commercial_authorized'=>false,'dispatch_authorized'=>false];
if (($argv[1]??'')==='cross') $v=json_decode(stream_get_contents(STDIN),true,12,JSON_THROW_ON_ERROR);
$read=['status'=>'fresh','data'=>T::decode(json_encode($v,JSON_THROW_ON_ERROR),$now)];
$row=['identity'=>$id,'observed_at'=>$e['observed_at'],'digest'=>$e['digest']];
$r=T::join([$row],$read,$now);
ck($r['counts']['priority-for-research']===1,'priority');
ck(T::join([array_replace($row,['digest'=>str_repeat('f',64)])],$read,$now)['rows'][$id]['state']==='observation-changed','binding');
ck(T::join([$row],$read,$now+86400)['rows'][$id]['state']==='stale','UTC rollover');
ck(T::join([$row],['status'=>'disabled','data'=>null],$now)['rows'][$id]['entry']===null,'disabled');
ck(T::join([array_replace($row,['identity'=>str_repeat('d',64)])],$read,$now)['counts']['not-reviewed']===1,'missing review');
ck(T::join([array_replace($row,['identity'=>str_repeat('f',64)])],$read,$now)['counts']['not-selected']===1,'outside selection');
foreach (['flag','state','count','duplicate','future'] as $case) {
 $bad=$v;
 switch($case){
 case 'flag': $bad['commercial_authorized']=true;break;
 case 'state': $bad['entries'][0]['state']='needs-evidence';break;
 case 'count': $bad['entries'][0]['local_ads']=null;break;
 case 'duplicate': $bad['entries'][]=$bad['entries'][0];break;
 case 'future': $bad['as_of']=$now+1;break;
 }
 try{T::decode(json_encode($bad,JSON_THROW_ON_ERROR),$now);throw new RuntimeException('Accepted '.$case);}
 catch(InvalidArgumentException|OutOfRangeException){ck(true,$case);}
}
echo "TREND_RADAR_VIEW_PASS $n\n";
