<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence {
    class VisibleCatalogPanel {
        public static function decode($payload,$now){return json_decode($payload,true,32,JSON_THROW_ON_ERROR)['rows'];}
        public static function persist($rows,$user){
            if($GLOBALS['persist_fail'])throw new \RuntimeException('simulated failure');
            $GLOBALS['saved']+=count($rows);return ['inserted'=>count($rows),'replayed'=>0];
        }
    }
}
namespace {
define('ABSPATH','/fixture/');define('DB_NAME','fixture');
$full=($argv[1]??'')==='full-authorized-synthetic';
$extended=$full||($argv[1]??'')==='authorized-synthetic';
if($full)define('BAKATA_DROPI_CATALOG_10000_AUTHORIZED',true);
if($extended)define('BAKATA_DROPI_CATALOG_1000_AUTHORIZED',true);
function add_action(...$args){}
function is_user_logged_in(){return $GLOBALS['allowed'];}
function current_user_can($cap){return $GLOBALS['allowed'];}
function check_ajax_referer(...$args){return $GLOBALS['nonce'];}
function get_current_user_id(){return 1;}
function get_option($k,$default=null){return $GLOBALS['state']??$default;}
function update_option($k,$v,$autoload=false){$GLOBALS['state']=$v;return true;}
function add_option($k,$v,$deprecated='',$autoload='no'){if($GLOBALS['state']!==null)return false;$GLOBALS['state']=$v;return true;}
function wp_json_encode($data,$flags=0){return json_encode($data,$flags|JSON_THROW_ON_ERROR);}
class Result extends \Exception {function __construct(public bool $ok,public array $data,public int $status=200){parent::__construct('result');}}
function wp_send_json_error($d,$s){throw new Result(false,$d,$s);}
function wp_send_json_success($d){throw new Result(true,$d);}
class FakeDB {
    public string $prefix='wp_';
    public bool $busy=false;
    function prepare($q,...$args){return $q;}
    function get_var($q){return str_contains($q,'GET_LOCK')&&$this->busy?'0':'1';}
}
class JPIODFW_ProductsModel {
    static function GetInstance(){return new self;}
    function getProducts($size,$offset,...$args){
        $GLOBALS['calls'][]=$offset;
        if($GLOBALS['state']['state']!=='reserved')throw new \RuntimeException('not reserved');
        if($GLOBALS['provider_fail'])return '429';
        $rows=[];
        for($i=0;$i<$size;$i++)$rows[]=(object)['id'=>($GLOBALS['repeat']?0:$offset)+$i+1,'name'=>'Synthetic','type'=>'SIMPLE','stock'=>0,'store'=>(object)['id'=>2,'store'=>'bakata.store']];
        return ['isSuccess'=>true,'objects'=>$rows];
    }
}
require dirname(__DIR__,2).'/infra/commerce-proxy/mu-plugins/bakata-session-catalog-pilot.php';
$root=dirname(__DIR__,2);
ck(hash_file('sha256',$root.'/infra/commerce-proxy/mu-plugins/bakata-session-catalog-pilot.php')===hash_file('sha256',$root.'/tools/dropify-quarantine/bakata-session-catalog-pilot.php'),'reader source parity');
$wpdb=new FakeDB;$allowed=true;$nonce=true;$state=null;$calls=[];$saved=0;$provider_fail=false;$persist_fail=false;$repeat=false;
$_SERVER['REQUEST_METHOD']='POST';
function ck($x,$m){if(!$x)throw new \RuntimeException($m);}
function op($v,$args=[]){$_POST=['op'=>$v]+$args;try{BakataSessionCatalogPilot::ajax();}catch(Result $r){return $r;}throw new \RuntimeException('no response');}
function startRange($from,$to){return op('start',['from_page'=>(string)$from,'to_page'=>(string)$to]);}
function step(){
 global $state;
 return op('step',['from_page'=>(string)($state['range_start']??1),'to_page'=>(string)($state['range_end']??3),'expected_page'=>(string)(($state['pages']??0)+1)]);
}
$nonce=false;ck(step()->status===403&&$calls===[],'nonce');$nonce=true;
$allowed=false;ck(step()->status===403&&$calls===[],'auth');$allowed=true;
ck(op('status')->data['state']==='new'&&$calls===[],'status no provider');
$wpdb->busy=true;ck(step()->status===409&&$calls===[],'lock');$wpdb->busy=false;
ck(!step()->ok&&$calls===[],'no implicit start');
ck(startRange(1,3)->ok&&$calls===[],'explicit initial range');
$r=step();ck($r->ok&&$r->data['unique']===10&&$calls===[0]&&$saved===10,'page one');
ck(!step()->ok&&$calls===[0],'cooldown');
$state['at']=time()-11;$r=step();ck($r->ok&&$r->data['unique']===20&&$calls===[0,10],'page two');
$state['at']=time()-11;$r=step();ck($r->ok&&$r->data['state']==='done'&&$r->data['unique']===30&&$saved===30,'page three');
ck(!step()->ok&&$calls===[0,10,20],'cap');
ck(op('status')->data['can_extend']===true,'extension available');
$r=startRange(4,10);ck($r->ok&&$r->data['target_pages']===10&&$r->data['unique']===30&&count($calls)===3,'extension preserves prior observations and makes no provider call');
ck(!startRange(4,10)->ok,'no repeated extension');
for($i=3;$i<10;$i++){
 $state['at']=time()-11;
 $r=step();ck($r->ok&&$r->data['unique']===($i+1)*10&&end($calls)===$i*10,'next page');
}
ck($r->data['state']==='done'&&$saved===100&&count($calls)===10&&$r->data['can_extend']===$extended,'100 limit');
ck(!step()->ok&&count($calls)===10,'no implicit overrun');
if($extended){
 $r=startRange(11,100);ck($r->ok&&$r->data['target_pages']===100&&$r->data['unique']===100&&count($calls)===10,'extend 1000 preserves checkpoint');
 ck(!startRange(11,100)->ok,'extension cannot repeat');
 for($i=10;$i<100;$i++){
  $state['at']=time()-11;
  $r=step();ck($r->ok&&$r->data['unique']===($i+1)*10&&end($calls)===$i*10,'next synthetic page');
 }
 ck($r->data['state']==='done'&&$saved===1000&&count($calls)===100&&$r->data['can_extend']===$full,'1000 cap');
 ck(count(array_unique($state['ids']))===1000&&count($r->data['last_ids'])===10,'unique and bounded UI');
 ck(!step()->ok&&count($calls)===100,'no implicit 1000 overrun');
 if($full){
  $r=startRange(101,1000);ck($r->ok&&$r->data['target_pages']===1000&&$r->data['unique']===1000&&count($calls)===100,'preserve 1000');
  ck(!startRange(101,1000)->ok,'no repeated full extension');
  for($i=100;$i<1000;$i++){
   $state['at']=time()-11;
   $r=step();ck($r->ok&&$r->data['unique']===($i+1)*10&&end($calls)===$i*10,'next full synthetic page');
  }
  ck($r->data['state']==='done'&&$saved===10000&&count($calls)===1000&&!$r->data['can_extend'],'10000 cap');
  ck(count(array_unique($state['ids']))===10000&&count($r->data['last_ids'])===10,'full unique bounded UI');
  ck(!startRange(1001,1001)->ok&&!step()->ok&&count($calls)===1000,'no full overrun');
 }else{
  ck(!startRange(101,1000)->ok&&count($calls)===100,'conditional permission not activated');
  $state['target_pages']=1000;$state['state']='ready';$state['at']=time()-11;$state['range_start']=101;$state['range_end']=1000;
  ck(!step()->ok&&count($calls)===100,'no unauthorized full resume');
 }
}else{
 ck(!startRange(11,100)->ok&&count($calls)===10,'no provider authorization');
 $state['target_pages']=100;$state['state']='ready';$state['at']=time()-11;$state['range_start']=11;$state['range_end']=100;
 ck(!step()->ok&&count($calls)===10,'deny unauthorized resumed checkpoint');
}

$state=null;ck(startRange(1,3)->ok,'failure range');$provider_fail=true;ck(!step()->ok&&$state['state']==='reserved'&&$state['pages']===0,'provider fail');
$provider_fail=false;$before=count($calls);ck(!step()->ok&&count($calls)===$before,'uncertain no retry');
$state=null;ck(startRange(1,3)->ok,'persistence range');$persist_fail=true;ck(!step()->ok&&$state['state']==='reserved'&&$state['ids']===[],'persist fail');
$persist_fail=false;$state=null;ck(startRange(1,3)->ok,'repeat range');ck(step()->ok,'repeat setup');$state['at']=time()-11;$repeat=true;
ck(!step()->ok&&$state['state']==='reserved'&&$state['pages']===1,'repeated page stops');
echo $full?"SESSION_CATALOG_10000_SYNTHETIC_PASS\n":($extended?"SESSION_CATALOG_1000_SYNTHETIC_PASS\n":"SESSION_CATALOG_DEFAULT_DENIAL_PASS\n");
}
