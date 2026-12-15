<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/AdminCharts.php';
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
    $midnight=strtotime($d['as_of'].'T23:59:59Z');
    touch($path,$midnight);
    ck(V::read($path,$midnight+2)['status']==='stale');
    touch($path,$now);
  chmod($path,0666);ck(V::read($path,$now)['status']==='invalid');
  chmod($path,0640);file_put_contents($path,'{}');touch($path,$now);
  ck(V::read($path,$now)['status']==='invalid');
}finally{unlink($path);}
ck(V::read($path)['status']==='missing');

require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/AdminPanel.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/MarketingCenterPanel.php';
function current_user_can(string $cap):bool {return $GLOBALS['allowed']&&$cap==='manage_options';}
function wp_die(string $message,string $title,array $args):never {throw new LogicException((string)$args['response']);}
function add_action(string $hook,array $callback,int $priority=10):void {$GLOBALS['hooks'][]=$hook;}
function add_submenu_page(...$args):void {$GLOBALS['menu']=$args;}
function esc_html(string $v):string {return htmlspecialchars($v,ENT_QUOTES|ENT_SUBSTITUTE,'UTF-8');}
function esc_url(string $v):string {return str_starts_with($v,'https://')?htmlspecialchars($v,ENT_QUOTES,'UTF-8'):'';}
function admin_url(string $p=''):string {return 'https://example.test/wp-admin/'.$p;}
$GLOBALS['allowed']=false;$GLOBALS['hooks']=[];
use Bakata\Core\Intelligence\MarketingCenterPanel as P;
P::register();ck($GLOBALS['hooks']===['admin_menu']);
P::menu();ck($GLOBALS['menu'][3]==='manage_options');
try{P::render();throw new RuntimeException('subscriber allowed');}
catch(LogicException $e){ck($e->getMessage()==='403');}
$GLOBALS['allowed']=true;putenv('BAKATA_MARKETING_AUTO=0');
ob_start();P::render();$html=ob_get_clean();
ck(str_contains($html,'Publicación privada no habilitada')&&str_contains($html,'No se muestran evaluaciones simuladas')&&str_contains($html,'page=bakata-funnel'));
ck(!str_contains($html,'Resultado del experimento'));

$paid=P::paidSummary($d['variants']);
ck($paid['ad_spend_minor']===$d['totals']['ad_spend_minor']);
ck($paid['retained_orders']===array_sum(array_column($d['variants'],'retained_orders')));
ck($paid['retained_revenue_minor']===array_sum(array_column($d['variants'],'retained_revenue_minor')));
ck(P::paidSummary([])===['ad_spend_minor'=>0,'placed_orders'=>0,'retained_orders'=>0,'retained_revenue_minor'=>0]);
ck(P::filterVariants($d['variants'],'missing','')===[]);
ck(P::filterVariants($d['variants'],'','')===$d['variants']);
$selection=['bk_product'=>$d['product_ref'],'bk_experiment'=>$d['experiment_ref'],'bk_evaluation'=>$d['evaluation_sha256']];
ck(P::matchesSelection($d,$selection));
foreach ($selection as $key=>$value) {
    $bad=$selection;unset($bad[$key]);ck(!P::matchesSelection($d,$bad));
    $bad=$selection;$bad[$key]='different';ck(!P::matchesSelection($d,$bad));
    $bad=$selection;$bad[$key]=[$value];ck(!P::matchesSelection($d,$bad));
}
ck(P::reviewTone('suspend-review')==='error'&&P::reviewTone('invalid')==='muted');
echo "Marketing center contract passed\n";
