<?php
declare(strict_types=1);
foreach(['AdminCharts','MarketingCenterSnapshot','MarketingPortfolioSnapshot','MarketingPortfolioView','AdminPanel','MarketingPortfolioPanel'] as $c)
    require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/'.$c.'.php';
use Bakata\Core\Intelligence\MarketingPortfolioSnapshot as S;
use Bakata\Core\Intelligence\MarketingPortfolioView as V;
use Bakata\Core\Intelligence\MarketingPortfolioPanel as P;
function ck(bool $ok):void {if(!$ok)throw new RuntimeException('Portfolio contract failed');}
function reject(string $raw):void {try{S::decode($raw);}catch(Throwable $e){return;}throw new RuntimeException('Invalid accepted');}
function encode(array $d):string {
    unset($d['portfolio_sha256']);ksort($d);
    $d['portfolio_sha256']=hash('sha256',json_encode($d,JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES));ksort($d);
    return json_encode($d,JSON_THROW_ON_ERROR|JSON_UNESCAPED_SLASHES);
}
$raw=trim(stream_get_contents(STDIN));$d=S::decode($raw);
ck($d['experiment_count']===1&&$d['experiments'][0]['totals']['contribution_minor']===-200000);
ck($d['experiments'][0]['paid_attributed']['roas_retained']===['denominator'=>1,'numerator'=>15]);
foreach(['spend_authorized','execution_authorized','comparative_winner_declared'] as $k){
    $bad=$d;$bad[$k]=true;reject(encode($bad));
}
$bad=$d;$bad['portfolio_totals']=[];reject(encode($bad));
$bad=$d;$bad['experiments'][0]['totals']['contribution_minor']++;reject(encode($bad));
$bad=$d;$bad['experiments'][0]['paid_attributed']['roas_retained']['numerator']++;reject(encode($bad));
$bad=$d;$bad['experiments'][]=$bad['experiments'][0];$bad['experiment_count']=2;$bad['ledger_experiment_count']=2;reject(encode($bad));
reject(str_replace('"currency":"COP"','"currency":"COP","currency":"COP"',$raw));
reject(str_repeat('x',262145));
$path=tempnam(sys_get_temp_dir(),'portfolio-');$link=$path.'.link';
try{
    $now=strtotime($d['as_of'].'T12:00:00Z');
    file_put_contents($path,$raw);chmod($path,0640);touch($path,$now);
    ck(V::read($path,$now)['status']==='fresh');
    ck(V::read($path,$now+901)['status']==='stale');
    $midnight=strtotime($d['as_of'].'T23:59:59Z');
    touch($path,$midnight);
    ck(V::read($path,$midnight+2)['status']==='stale');
    touch($path,$now);
    ck(symlink($path,$link));ck(V::read($link,$now)['status']==='invalid');unlink($link);
    ck(link($path,$link));ck(V::read($path,$now)['status']==='invalid');unlink($link);
    chmod($path,0666);ck(V::read($path,$now)['status']==='invalid');
}finally{if(file_exists($link)||is_link($link))unlink($link);unlink($path);}
ck(V::read($path)['status']==='missing');
function current_user_can(string $cap):bool {return $GLOBALS['allowed']&&$cap==='manage_options';}
function wp_die(string $message,string $title,array $args):never {throw new LogicException((string)$args['response']);}
function add_action(string $hook,array $callback,int $priority=10):void {$GLOBALS['hooks'][]=$hook;}
function add_submenu_page(...$args):void {$GLOBALS['menu']=$args;}
function esc_html(string $v):string {return htmlspecialchars($v,ENT_QUOTES|ENT_SUBSTITUTE,'UTF-8');}
function esc_url(string $v):string {return str_starts_with($v,'https://')?htmlspecialchars($v,ENT_QUOTES,'UTF-8'):'';}
function admin_url(string $p=''):string {return 'https://example.test/wp-admin/'.$p;}
$GLOBALS['allowed']=false;$GLOBALS['hooks']=[];
P::register();ck($GLOBALS['hooks']===['admin_menu']);P::menu();ck($GLOBALS['menu'][3]==='manage_options');
try{P::render();throw new RuntimeException('Subscriber allowed');}catch(LogicException $e){ck($e->getMessage()==='403');}
$GLOBALS['allowed']=true;putenv('BAKATA_MARKETING_PORTFOLIO_AUTO=0');
ob_start();P::render();$html=ob_get_clean();
ck(str_contains($html,'Publicación del portafolio no habilitada')&&str_contains($html,'No se muestran experimentos simulados')&&str_contains($html,'page=bakata-funnel'));
ck(P::filterExperiments($d['experiments'],'','')===$d['experiments']);
ck(P::filterExperiments($d['experiments'],'missing','')===[]);
ck(P::filterExperiments($d['experiments'],'','',$d['experiments'][0]['experiment_ref'])===$d['experiments']);
ck(P::filterExperiments($d['experiments'],'','',$d['experiments'][0]['product_ref'])===$d['experiments']);
ck(P::filterExperiments($d['experiments'],'','','no-such-experiment-000')===[]);
ck(P::filterExperiments($d['experiments'],$d['experiments'][0]['platform'],$d['experiments'][0]['recommendation'])===$d['experiments']);
echo "Marketing portfolio contract passed\n";
