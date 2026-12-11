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
$wpdb=new FakeDB;$allowed=true;$nonce=true;$state=null;$calls=[];$saved=0;$provider_fail=false;$persist_fail=false;$repeat=false;
$_SERVER['REQUEST_METHOD']='POST';
function ck($x,$m){if(!$x)throw new \RuntimeException($m);}
function op($v){$_POST=['op'=>$v];try{BakataSessionCatalogPilot::ajax();}catch(Result $r){return $r;}throw new \RuntimeException('no response');}
$nonce=false;ck(op('step')->status===403&&$calls===[],'nonce');$nonce=true;
$allowed=false;ck(op('step')->status===403&&$calls===[],'auth');$allowed=true;
ck(op('status')->data['state']==='new'&&$calls===[],'status no provider');
$wpdb->busy=true;ck(op('step')->status===409&&$calls===[],'lock');$wpdb->busy=false;
$r=op('step');ck($r->ok&&$r->data['unique']===10&&$calls===[0]&&$saved===10,'page one');
ck(!op('step')->ok&&$calls===[0],'cooldown');
$state['at']=time()-11;$r=op('step');ck($r->ok&&$r->data['unique']===20&&$calls===[0,10],'page two');
$state['at']=time()-11;$r=op('step');ck($r->ok&&$r->data['state']==='done'&&$r->data['unique']===30&&$saved===30,'page three');
ck(!op('step')->ok&&$calls===[0,10,20],'cap');
ck(op('status')->data['can_extend']===true,'extension available');
$r=op('extend');ck($r->ok&&$r->data['target_pages']===10&&$r->data['unique']===30&&count($calls)===3,'extension preserves prior observations and makes no provider call');
ck(!op('extend')->ok,'no repeated extension');
for($i=3;$i<10;$i++){
 $state['at']=time()-11;
 $r=op('step');ck($r->ok&&$r->data['unique']===($i+1)*10&&end($calls)===$i*10,'next page');
}
ck($r->data['state']==='done'&&$saved===100&&count($calls)===10&&!$r->data['can_extend'],'100 limit');
ck(!op('step')->ok&&!op('extend')->ok&&count($calls)===10,'no overrun');

$state=null;$provider_fail=true;ck(!op('step')->ok&&$state['state']==='reserved'&&$state['pages']===0,'provider fail');
$provider_fail=false;$before=count($calls);ck(!op('step')->ok&&count($calls)===$before,'uncertain no retry');
$state=null;$persist_fail=true;ck(!op('step')->ok&&$state['state']==='reserved'&&$state['ids']===[],'persist fail');
$persist_fail=false;$state=null;ck(op('step')->ok,'repeat setup');$state['at']=time()-11;$repeat=true;
ck(!op('step')->ok&&$state['state']==='reserved'&&$state['pages']===1,'repeated page stops');
echo "SESSION_CATALOG_WORKFLOW_PASS 26\n";
}
