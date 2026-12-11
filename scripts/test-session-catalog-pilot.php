<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence {
    final class VisibleCatalogPanel {
        public static function decode(string $json,int $now): array { return json_decode($json,true,12,JSON_THROW_ON_ERROR)['rows']; }
        public static function persist(array $rows,int $owner): array { return ['inserted'=>count($rows),'replayed'=>0]; }
    }
}
namespace {
    define('ABSPATH',__DIR__);
    define('DB_NAME','synthetic');
    define('BAKATA_DROPI_CATALOG_1000_AUTHORIZED',true);
    // Deliberately no authorization for the 1000-page trial.
    function add_action(...$args): void {}
    function is_user_logged_in(): bool {return true;}
    function current_user_can($cap): bool {return $GLOBALS['allowed'];}
    function get_current_user_id(): int {return 1;}
    function check_ajax_referer(...$args): bool {return $GLOBALS['nonce_ok'];}
    function get_option($key,$default=null) {return $GLOBALS['checkpoint']??$default;}
    function update_option($key,$value,$autoload): bool {$GLOBALS['checkpoint']=$value;return true;}
    function add_option($key,$value,...$args): bool {if(isset($GLOBALS['checkpoint']))return false;$GLOBALS['checkpoint']=$value;return true;}
    function wp_json_encode($value,$flags=0): string {return json_encode($value,$flags|JSON_THROW_ON_ERROR);}
    final class Response extends \Exception {
        public function __construct(public bool $ok,public array $data,public int $http) {parent::__construct();}
    }
    function wp_send_json_success($data): never {throw new Response(true,$data,200);}
    function wp_send_json_error($data,$code=400): never {throw new Response(false,$data,$code);}
    final class Database {
        public string $prefix='wp_';
        public function prepare($query,...$args): string {return $query;}
        public function get_var($query): string {return '1';}
    }
    final class JPIODFW_ProductsModel {
        public static array $offsets=[];
        public static bool $fail=false;
        public static function GetInstance(): self {return new self();}
        public function getProducts(...$args): array {
            self::$offsets[]=$args[1];
            if(self::$fail)return ['isSuccess'=>false];
            $rows=[];
            for($i=1;$i<=10;$i++)$rows[]=(object)['id'=>(string)($args[1]+$i),'name'=>'Synthetic','store'=>(object)['id'=>2,'store'=>'bakata.store']];
            return ['isSuccess'=>true,'objects'=>$rows];
        }
    }
    $GLOBALS['allowed']=true;$GLOBALS['nonce_ok']=true;$GLOBALS['wpdb']=new Database();
    require __DIR__.'/../tools/dropify-quarantine/bakata-session-catalog-pilot.php';
    function ck(bool $ok,string $message): void {if(!$ok)throw new \RuntimeException($message);}
    function request(string $op,array $extra=[],bool $ok=true): array {
        $_SERVER['REQUEST_METHOD']='POST';$_POST=['op'=>$op]+$extra;
        try {BakataSessionCatalogPilot::ajax();}catch(Response $r){ck($r->ok===$ok,'Unexpected response for '.$op);return $r->data;}
        throw new \RuntimeException('No JSON response');
    }
    function checkpoint(int $pages,int $target,string $state): array {
        return ['version'=>1,'owner'=>1,'pages'=>$pages,'ids'=>$pages?array_map('strval',range(1,$pages*10)):[],'at'=>0,'state'=>$state,'target_pages'=>$target];
    }
    $GLOBALS['checkpoint']=checkpoint(606,1000,'reserved');
    $before=$GLOBALS['checkpoint'];
    $s=request('status');ck($s['pages']===606&&$s['unique']===6060&&$s['state']==='reserved'&&!$s['can_start']&&!$s['can_resume'],'Legacy reserved checkpoint');
    request('start',['from_page'=>'607','to_page'=>'610'],false);request('resume',[],false);request('step',[],false);
    ck($before===$GLOBALS['checkpoint']&&JPIODFW_ProductsModel::$offsets===[],'Reserved checkpoint unchanged; zero calls');
    $GLOBALS['checkpoint']=checkpoint(2,10,'ready');
    $s=request('status');ck($s['can_start']&&$s['next_page']===3,'Legacy ready checkpoint');
    foreach([['from_page'=>'4','to_page'=>'5'],['from_page'=>'2','to_page'=>'5'],['from_page'=>'3','to_page'=>'11'],['from_page'=>'3','to_page'=>'2'],['from_page'=>['3'],'to_page'=>'5']] as $range)request('start',$range,false);
    ck($GLOBALS['checkpoint']===checkpoint(2,10,'ready'),'Invalid ranges did not mutate');
    $range=['from_page'=>'3','to_page'=>'4'];
    $s=request('start',$range);ck($s['can_step']&&$s['range_start']===3&&$s['range_end']===4,'Range admitted');
    request('start',$range,false);request('pause',['from_page'=>'3','to_page'=>'5'],false);
    $s=request('pause',$range);ck($s['paused']&&!$s['can_step']&&$s['can_resume'],'Durable pause');
    request('step',$range+['expected_page'=>'3'],false);
    ck(request('status')['paused'],'Pause survives status request');
    $s=request('resume',$range);ck(!$s['paused']&&$s['can_step'],'Resume');
    request('step',$range+['expected_page'=>'4'],false);
    ck(JPIODFW_ProductsModel::$offsets===[],'No stale or paused step');
    $s=request('step',$range+['expected_page'=>'3']);ck($s['pages']===3&&$s['unique']===30,'First step');
    request('step',$range+['expected_page'=>'4'],false); // cooldown
    $GLOBALS['checkpoint']['at']=0;
    request('step',$range+['expected_page'=>'3'],false); // stale request
    $s=request('step',$range+['expected_page'=>'4']);ck($s['pages']===4&&!$s['can_step']&&$s['can_start'],'Range end');
    request('step',$range+['expected_page'=>'5'],false);
    ck(JPIODFW_ProductsModel::$offsets===[20,30],'Exact offsets only');
    $GLOBALS['checkpoint']['at']=0;
    $range2=['from_page'=>'5','to_page'=>'6'];request('start',$range2);
    request('pause',$range,false);request('resume',$range,false);request('step',$range+['expected_page'=>'5'],false);
    JPIODFW_ProductsModel::$fail=true;
    request('step',$range2+['expected_page'=>'5'],false);
    $s=request('status');ck($s['state']==='reserved'&&$s['pages']===4&&!$s['can_start']&&!$s['can_resume'],'Failure remains reserved');
    request('step',$range2+['expected_page'=>'5'],false);
    ck(JPIODFW_ProductsModel::$offsets===[20,30,40],'No retry after failure');
    $GLOBALS['checkpoint']=checkpoint(100,100,'done');
    $s=request('status');ck(!$s['can_start']&&$s['authorization_required'],'No unauthorized extension');
    request('start',['from_page'=>'101','to_page'=>'120'],false);
    $GLOBALS['checkpoint']=checkpoint(10,10,'done');
    $s=request('status');ck($s['can_start']&&$s['max_end']===100,'Authorized extension');
    request('start',['from_page'=>'11','to_page'=>'101'],false);
    $s=request('start',['from_page'=>'11','to_page'=>'12']);ck($s['target_pages']===100&&$s['range_end']===12,'Explicit bounded extension');
    $GLOBALS['allowed']=false;request('status',[],false);$GLOBALS['allowed']=true;
    $GLOBALS['nonce_ok']=false;request('status',[],false);$GLOBALS['nonce_ok']=true;
    ck(JPIODFW_ProductsModel::$offsets===[20,30,40],'Permission and status paths made no calls');
    echo "Session catalog pilot range tests PASS\n";
}
