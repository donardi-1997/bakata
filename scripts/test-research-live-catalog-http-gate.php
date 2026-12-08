<?php
declare(strict_types=1);
require __DIR__.'/../infra/research-worker/live-catalog-http-gate.php';
define('WP_CLI',true);
define('BAKATA_RESEARCH_LIVE_PILOT',true);
define('DISABLE_WP_CRON',true);
define('DISALLOW_FILE_MODS',true);
define('WP_HTTP_BLOCK_EXTERNAL',true);
define('WP_ACCESSIBLE_HOSTS','api.dropi.co');
$window=($argv[1]??'')==='--window';
$page=$window?13:2;
define('BAKATA_DROPIFY_BATCH_FIRST',$window?4:1);
define('BAKATA_DROPIFY_BATCH_LAST',$window?13:3);
define('BAKATA_DROPIFY_BATCH_UNTIL',time()+120);
define('BAKATA_DROPIFY_CATALOG_READ',true);
define('BAKATA_DROPIFY_CATALOG_APPROVED_STORE','7');
define('BAKATA_DROPIFY_CATALOG_APPROVED_OFFSET',($page-1)*10);
define('BAKATA_DROPIFY_CATALOG_APPROVED_QUERY','');
define('BAKATA_DROPIFY_CATALOG_APPROVED_UNTIL',BAKATA_DROPIFY_BATCH_UNTIL);
define('BAKATA_DROPIFY_CATALOG_APPROVAL_REF',bakata_catalog_batch_approval('pilot-ci',$page));

class WP_Error { public function __construct(public $code,public $message){} }
$environment='staging';$home='https://research.invalid';$cap=true;$filter=null;
function wp_get_environment_type(){return $GLOBALS['environment'];}
function home_url(){return $GLOBALS['home'];}
function site_url(){return $GLOBALS['home'];}
function current_user_can($cap){return $cap==='manage_options' && $GLOBALS['cap'];}
function bakata_catalog_batch_scope($run,$store,$page){return [$run,$store]===['pilot-ci','7'] && $page>=BAKATA_DROPIFY_BATCH_FIRST && $page<=BAKATA_DROPIFY_BATCH_LAST;}
function bakata_catalog_batch_approval($run,$page){return 'batch-'.hash('sha256',$run.':'.$page);}
function add_filter($name,$callback,$priority,$argc){
    if($name!=='pre_http_request'||$priority!==PHP_INT_MAX||$argc!==3)throw new RuntimeException('wrong hook');
    $GLOBALS['filter']=$callback;
}
class TestDb {
    public $options='wp_options';
    public $valid=true;
    public function prepare($sql,$name){
        if($name!=='bk_dropify_catalog_'.hash('sha256',BAKATA_DROPIFY_CATALOG_APPROVAL_REF))throw new RuntimeException('wrong receipt');
        return 'prepared';
    }
    public function get_var($prepared){
        return $this->valid && $prepared==='prepared' ? json_encode(['store'=>'7','offset'=>BAKATA_DROPIFY_CATALOG_APPROVED_OFFSET,'at'=>gmdate(DATE_ATOM)]) : null;
    }
}
$wpdb=new TestDb();
function check($v){if(!$v)throw new RuntimeException('Live HTTP fixture assertion failed');}
function blocked(callable $f){try{$f();}catch(RuntimeException $e){return;}throw new RuntimeException('Expected denial');}
$url='https://api.dropi.co/integrations/products/index';
$token='ci-live-token-not-real';
$scope=['run'=>'pilot-ci','store'=>'7','page'=>$page,'until'=>BAKATA_DROPIFY_BATCH_UNTIL,'attempt'=>str_repeat('a',32)];
$args=['method'=>'POST','sslverify'=>true,'reject_unsafe_urls'=>true,'redirection'=>0,'timeout'=>15,'blocking'=>true,'limit_response_size'=>524288,'cookies'=>[],
 'headers'=>['Content-Type'=>'application/json;charset=UTF-8','dropi-integration-key'=>$token],
 'body'=>json_encode(['startData'=>($page-1)*10,'pageSize'=>10,'order_type'=>'asc','order_by'=>'id','keywords'=>'','active'=>true,'no_count'=>true,'integration'=>true,'get_stock'=>false])];
$verified=true;
$verify=static function($value)use(&$verified,$scope){return $verified && $value===$scope;};
$make=static function(){$g=new BakataLiveCatalogHttpGate();$g->install();return $g;};
$environment='production';blocked(fn()=>$make());$environment='staging';
putenv('BAKATA_RESEARCH_FIXTURE=1');blocked(fn()=>$make());putenv('BAKATA_RESEARCH_FIXTURE');
$g=$make();
check(($filter)(false,$args,$url) instanceof WP_Error);
$g->arm($scope,$token,$verify);
check(($filter)(false,$args,$url)===false && $g->admitted()===1);
check(($filter)(false,$args,$url) instanceof WP_Error);
blocked(fn()=>$g->arm($scope,$token,$verify));
foreach (['host','tls','body','receipt','reservation','preempted','identity'] as $case) {
    $g=$make();$g->arm($scope,$token,$verify);$bad=$args;$dst=$url;$pre=false;
    if($case==='host')$dst='https://api.dropi.co/integrations/orders';
    if($case==='tls')$bad['sslverify']=false;
    if($case==='body')$bad['body']=str_replace('"pageSize":10','"pageSize":20',$args['body']);
    if($case==='receipt')$wpdb->valid=false;
    if($case==='reservation')$verified=false;
    if($case==='preempted')$pre=['response'=>['code'=>200]];
    if($case==='identity')$home='https://bakata.store';
    check(($filter)($pre,$bad,$dst) instanceof WP_Error && $g->admitted()===0);
    $wpdb->valid=true;$verified=true;$home='https://research.invalid';
    check(($filter)(false,$args,$url) instanceof WP_Error);
}
$g=$make();$verified=false;blocked(fn()=>$g->arm($scope,$token,$verify));$verified=true;
check(($filter)(false,$args,$url) instanceof WP_Error);
foreach ([BAKATA_DROPIFY_BATCH_FIRST-1,BAKATA_DROPIFY_BATCH_LAST+1] as $outside) {
    $g=$make();$badScope=$scope;$badScope['page']=$outside;
    blocked(fn()=>$g->arm($badScope,$token,static fn($s)=>true));
}
$g=$make();$home='https://bakata.store';blocked(fn()=>$g->arm($scope,$token,$verify));$home='https://research.invalid';
$g=$make();$g->arm($scope,$token,$verify);
ob_start();var_dump($g);$debug=ob_get_clean();check(!str_contains($debug,$token));blocked(fn()=>serialize($g));
echo "Live catalog HTTP gate: exact single admission, bootstrap denial and fail-closed mutations PASS (no network).\n";
