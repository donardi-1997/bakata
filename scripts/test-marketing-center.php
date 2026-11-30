<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/MarketingCenterSnapshot.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/MarketingPublishedView.php';
use Bakata\Core\Intelligence\MarketingCenterSnapshot as S;
use Bakata\Core\Intelligence\MarketingPublishedView as V;
function ck(bool $ok):void {if(!$ok) throw new RuntimeException('marketing contract failed');}
function reject(string $raw):void {try{S::decode($raw);}catch(Throwable $e){return;}throw new RuntimeException('invalid accepted');}
$raw=stream_get_contents(STDIN);$d=S::decode($raw);
ck($d['totals']['contribution_minor']===-200000);
ck($d['variants'][0]['impressions']===1000);
ck($d['variants'][0]['retained_orders']===1);
foreach(['spend_authorized','winner_declared'] as $k){$bad=$d;$bad[$k]=true;reject(json_encode($bad,JSON_THROW_ON_ERROR));}
$bad=$d;$bad['totals']['ad_spend_minor']++;reject(json_encode($bad,JSON_THROW_ON_ERROR));
$bad=$d;$bad['variants'][0]['retained_orders']=99;reject(json_encode($bad,JSON_THROW_ON_ERROR));
$bad=$d;$bad['variants'][1]=$bad['variants'][0];reject(json_encode($bad,JSON_THROW_ON_ERROR));
reject(str_replace('"currency":"COP"','"currency":"COP","currency":"COP"',trim($raw)));
reject(str_repeat('x',262145));
$path=tempnam(sys_get_temp_dir(),'mkt-');
try{
  $now=strtotime($d['as_of'].'T12:00:00Z');
  file_put_contents($path,trim($raw));chmod($path,0640);touch($path,$now);
  ck(V::read($path,$now)['status']==='fresh');
  ck(V::read($path,$now+901)['status']==='stale');
  chmod($path,0666);ck(V::read($path,$now)['status']==='invalid');
  chmod($path,0640);file_put_contents($path,'{}');touch($path,$now);
  ck(V::read($path,$now)['status']==='invalid');
}finally{unlink($path);}
ck(V::read($path)['status']==='missing');
echo "Marketing center contract passed\n";
