<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence {
    final class VisibleCatalogPanel {
        public static function decode(string $json,int $now): array { return json_decode($json,true,12,JSON_THROW_ON_ERROR)['rows']; }
        public static bool $fail=false;
        public static array $writes=[];
        public static function persist(array $rows,int $owner): array {
            if (self::$fail) throw new \RuntimeException('Synthetic archive failure');
            self::$writes[]=array_column($rows,'external_id');
            return ['inserted'=>count($rows),'replayed'=>0];
        }
    }
}
namespace {
    define('ABSPATH',__DIR__);
    define('DB_NAME','synthetic');
    define('BAKATA_DROPI_CATALOG_1000_AUTHORIZED',true);
    // Deliberately no authorization for the 1000-page trial.
    $GLOBALS['hooks']=[];
    function add_action($hook,$callback,$priority=10): void {$GLOBALS['hooks'][$hook][$callback[0].'::'.$callback[1]]=$priority;}
    function has_action($hook,$callback) {return $GLOBALS['hooks'][$hook][$callback[0].'::'.$callback[1]]??false;}
    function remove_action($hook,$callback,$priority=10): bool {
        if (has_action($hook,$callback)!==$priority)return false;
        unset($GLOBALS['hooks'][$hook][$callback[0].'::'.$callback[1]]);return true;
    }
    function is_user_logged_in(): bool {return true;}
    function current_user_can($cap): bool {return $GLOBALS['allowed'];}
    function get_current_user_id(): int {return 1;}
    function check_ajax_referer(...$args): bool {return $GLOBALS['nonce_ok'];}
    function get_option($key,$default=null) {return $GLOBALS['checkpoint']??$default;}
    function update_option($key,$value,$autoload): bool {
        if (($GLOBALS['fail_commit']??false)&&$value['state']!=='reserved'&&($GLOBALS['checkpoint']['attempt_phase']??null)==='checkpoint-unconfirmed') return false;
        $GLOBALS['checkpoint']=$value;return true;
    }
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
        public static array $sizes=[];
        public static ?string $failure=null;
        public static bool $fail=false;
        public static bool $bad_projection=false;
        public static function GetInstance(): self {return new self();}
        public function getProducts(...$args): array|string {
            self::$offsets[]=$args[1];self::$sizes[]=$args[0];
            if(self::$failure!==null)return self::$failure;
            if(self::$fail)return ['isSuccess'=>false];
            if(self::$bad_projection)return ['isSuccess'=>true,'objects'=>[(object)['id'=>'1']]];
            $rows=[];
            for($i=1;$i<=$args[0];$i++)$rows[]=(object)['id'=>(string)($args[1]+$i),'name'=>'Synthetic','store'=>(object)['id'=>2,'store'=>'bakata.store']];
            return ['isSuccess'=>true,'objects'=>$rows];
        }
    }
    $GLOBALS['allowed']=true;$GLOBALS['nonce_ok']=true;$GLOBALS['wpdb']=new Database();
    function ck(bool $ok,string $message): void {if(!$ok)throw new \RuntimeException($message);}
    define('WPMU_PLUGIN_DIR',realpath(__DIR__.'/../tools/dropify-quarantine'));
    require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/SessionCatalogRelease.php';
    $release=\Bakata\Core\Intelligence\SessionCatalogRelease::class;
    ck(!$release::register()&&$GLOBALS['hooks']===[],'No reader introduced on unconfigured host');
    require WPMU_PLUGIN_DIR.'/bakata-session-catalog-pilot.php';
    // Reject unreviewed registration priority; leave the old callbacks untouched.
    remove_action('admin_footer',[BakataSessionCatalogPilot::class,'footer']);
    add_action('admin_footer',[BakataSessionCatalogPilot::class,'footer'],11);
    $previous=$GLOBALS['hooks'];ck(!$release::register()&&$GLOBALS['hooks']===$previous,'Unknown legacy hook scheme unchanged');
    remove_action('admin_footer',[BakataSessionCatalogPilot::class,'footer'],11);
    add_action('admin_footer',[BakataSessionCatalogPilot::class,'footer']);
    ck($release::register()&&$release::register(),'Release handoff and idempotency');
    ck($GLOBALS['hooks']===['wp_ajax_bakata_session_catalog_pilot'=>['BakataReleaseSessionCatalogPilot::ajax'=>10],'admin_footer'=>['BakataReleaseSessionCatalogPilot::footer'=>10]],'Exactly one release callback per hook');
    ck(JPIODFW_ProductsModel::$offsets===[]&&!isset($GLOBALS['checkpoint']),'No provider call or checkpoint write at bootstrap');
    function request(string $op,array $extra=[],bool $ok=true): array {
        $_SERVER['REQUEST_METHOD']='POST';$_POST=['op'=>$op]+$extra;
        try {BakataReleaseSessionCatalogPilot::ajax();}catch(Response $r){ck($r->ok===$ok,'Unexpected response for '.$op);return $r->data;}
        throw new \RuntimeException('No JSON response');
    }
    function checkpoint(int $pages,int $target,string $state): array {
        return ['version'=>1,'owner'=>1,'pages'=>$pages,'ids'=>$pages?array_map('strval',range(1,$pages*10)):[],'at'=>0,'state'=>$state,'target_pages'=>$target];
    }
    $GLOBALS['checkpoint']=checkpoint(606,1000,'reserved');
    $before=$GLOBALS['checkpoint'];
    $s=request('status');ck($s['pages']===606&&$s['unique']===6060&&$s['state']==='reserved'&&$s['attempt_phase']==='legacy-unknown'&&!$s['can_start']&&!$s['can_resume'],'Legacy reserved checkpoint');
    request('start',['from_page'=>'607','to_page'=>'610'],false);request('resume',[],false);request('step',[],false);
    request('recover',['expected_page'=>'607','confirm'=>'repeat-once'],false);
    ck(!$s['can_recover']&&$before===$GLOBALS['checkpoint']&&JPIODFW_ProductsModel::$offsets===[],'Reserved checkpoint unchanged; zero calls');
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
    $s=request('step',$range+['expected_page'=>'3']);ck($s['pages']===3&&$s['unique']===30&&$s['attempt_phase']===null&&!isset($GLOBALS['checkpoint']['attempt_phase']),'First step clears diagnostic phase');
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
    $s=request('status');ck($s['state']==='reserved'&&$s['pages']===4&&$s['attempt_phase']==='provider-unconfirmed'&&!$s['can_start']&&!$s['can_resume'],'Failure remains reserved');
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
    // Independent synthetic failures in each later stage. No automatic retry.
    JPIODFW_ProductsModel::$fail=false;
    $base=checkpoint(2,10,'ready');
    foreach (['projection-unconfirmed','archive-unconfirmed','checkpoint-unconfirmed'] as $phase) {
        $GLOBALS['checkpoint']=$base;
        $range=['from_page'=>'3','to_page'=>'3'];
        request('start',$range);
        JPIODFW_ProductsModel::$bad_projection=$phase==='projection-unconfirmed';
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$fail=$phase==='archive-unconfirmed';
        $GLOBALS['fail_commit']=$phase==='checkpoint-unconfirmed';
        request('step',$range+['expected_page'=>'3'],false);
        $s=request('status');
        ck($s['state']==='reserved'&&$s['attempt_phase']===$phase&&$s['pages']===2&&$s['unique']===20&&!$s['can_resume']&&!$s['can_start'],'Durable phase '.$phase);
        $before=$GLOBALS['checkpoint'];$calls=count(JPIODFW_ProductsModel::$offsets);
        request('step',$range+['expected_page'=>'3'],false);
        ck($before===$GLOBALS['checkpoint']&&count(JPIODFW_ProductsModel::$offsets)===$calls,'No retry '.$phase);
    }
    $GLOBALS['checkpoint']=$base+['attempt_phase'=>'provider-unconfirmed'];
    request('status',[],false);
    $GLOBALS['checkpoint']=checkpoint(2,10,'reserved')+['attempt_phase'=>'arbitrary'];
    request('status',[],false);
    // The grant is scoped to one exact legacy checkpoint, and is consumed before I/O.
    $GLOBALS['fail_commit']=false;JPIODFW_ProductsModel::$bad_projection=false;
    \Bakata\Core\Intelligence\VisibleCatalogPanel::$fail=false;
    $legacy=checkpoint(2,10,'reserved');
    define('BAKATA_DROPI_CATALOG_LEGACY_RECOVERY',['page'=>3,'expires_at'=>time()+600,'checkpoint_sha256'=>hash('sha256',serialize($legacy))]);
    $GLOBALS['checkpoint']=$legacy;
    $count=count(JPIODFW_ProductsModel::$offsets);
    ck(request('status')['can_recover'],'Exact grant available');
    request('recover',['expected_page'=>'4','confirm'=>'repeat-once'],false);
    request('recover',['expected_page'=>'3'],false);
    $GLOBALS['checkpoint']['at']=1;
    request('recover',['expected_page'=>'3','confirm'=>'repeat-once'],false);
    ck(count(JPIODFW_ProductsModel::$offsets)===$count,'Rejected recover made no call');
    $GLOBALS['checkpoint']=$legacy;
    $s=request('recover',['expected_page'=>'3','confirm'=>'repeat-once']);
    ck($s['pages']===3&&$s['unique']===30&&$s['can_start']&&!$s['can_recover']&&array_slice(JPIODFW_ProductsModel::$offsets,$count)===[20],'Exactly one recovery, next range unlocked');
    request('recover',['expected_page'=>'3','confirm'=>'repeat-once'],false);
    // Synthetic reset tests a failure independently; a real failed grant cannot be replayed.
    $GLOBALS['checkpoint']=$legacy;JPIODFW_ProductsModel::$fail=true;
    request('recover',['expected_page'=>'3','confirm'=>'repeat-once'],false);
    ck(!request('status')['can_recover']&&$GLOBALS['checkpoint']['attempt_phase']==='provider-unconfirmed','Failure consumes grant');
    request('recover',['expected_page'=>'3','confirm'=>'repeat-once'],false);
    ck(count(JPIODFW_ProductsModel::$offsets)===$count+2,'No second call after success or failure');
    // A new grant is bound to a failed legacy recovery, never the old grant.
    $failed=checkpoint(2,10,'reserved')+['attempt_phase'=>'provider-unconfirmed'];
    define('BAKATA_DROPI_CATALOG_SPLIT_RECOVERY',['page'=>3,'expires_at'=>time()+600,'checkpoint_sha256'=>hash('sha256',serialize($failed))]);
    $GLOBALS['checkpoint']=$failed;JPIODFW_ProductsModel::$fail=false;
    $n=count(JPIODFW_ProductsModel::$offsets);$writes=count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes);
    ck(request('status')['recovery_part']===1,'First half authorized');
    request('recover',['expected_page'=>'3','confirm'=>'split-2'],false);
    $s=request('recover',['expected_page'=>'3','confirm'=>'split-1']);
    ck($s['pages']===2&&$s['unique']===20&&$s['staged_count']===5&&$s['attempt_phase']==='split-first-confirmed'&&!$s['can_recover'],'First half staged without advancing');
    ck(count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes)===$writes,'First half not archived');
    request('recover',['expected_page'=>'3','confirm'=>'split-2'],false);
    $GLOBALS['checkpoint']['at']=0; // synthetic passage of cooldown
    ck(request('status')['recovery_part']===2,'Second half authorized');
    request('recover',['expected_page'=>'3','confirm'=>'split-1'],false);
    $s=request('recover',['expected_page'=>'3','confirm'=>'split-2']);
    ck($s['pages']===3&&$s['unique']===30&&$s['can_start']&&!$s['can_recover']&&!isset($GLOBALS['checkpoint']['split_stage']),'Both halves committed');
    ck(array_slice(JPIODFW_ProductsModel::$offsets,$n)===[20,25]&&array_slice(JPIODFW_ProductsModel::$sizes,$n)===[5,5],'Exact split offsets and sizes');
    ck(count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes)===$writes+1&&end(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes)===array_map('strval',range(21,30)),'Single archive batch');
    request('recover',['expected_page'=>'3','confirm'=>'split-2'],false);
    // Independent failure fixture: failed first half consumes the grant, no second query.
    $GLOBALS['checkpoint']=$failed;JPIODFW_ProductsModel::$failure='Consulta de catálogo rechazada (HTTP 429).';
    request('recover',['expected_page'=>'3','confirm'=>'split-1'],false);
    $s=request('status');ck(!$s['can_recover']&&$s['provider_failure']==='http-429'&&$s['pages']===2,'Sanitized failure and stop');
    request('recover',['expected_page'=>'3','confirm'=>'split-2'],false);
    ck(count(JPIODFW_ProductsModel::$offsets)===$n+3,'No retry or automatic second call');
    $GLOBALS['checkpoint']=$failed;JPIODFW_ProductsModel::$failure=null;
    request('recover',['expected_page'=>'3','confirm'=>'split-1']);
    $GLOBALS['checkpoint']['at']=0;
    JPIODFW_ProductsModel::$failure='No se pudo consultar el catálogo.';
    request('recover',['expected_page'=>'3','confirm'=>'split-2'],false);
    $s=request('status');ck(!$s['can_recover']&&$s['staged_count']===5&&$s['pages']===2&&$s['provider_failure']==='transport','Second half failure preserves staging and blocks');
    request('recover',['expected_page'=>'3','confirm'=>'split-2'],false);
    ck(count(JPIODFW_ProductsModel::$offsets)===$n+5,'No repeat after second failure');
    define('BAKATA_DROPI_CATALOG_10000_AUTHORIZED',true);
    $GLOBALS['checkpoint']=checkpoint(606,1000,'reserved')+['attempt_phase'=>'provider-unconfirmed','provider_failure'=>'transport'];
    JPIODFW_ProductsModel::$failure=null;
    $s=request('status');ck($s['editable_range']&&$s['can_start']&&$s['suggested_from']===608&&$s['blocked_pages']===[607],'Failed page permits other range');
    $n=count(JPIODFW_ProductsModel::$offsets);
    request('start',['from_page'=>'607','to_page'=>'609'],false);
    request('start',['from_page'=>'900','to_page'=>'1001'],false);
    $r=['from_page'=>'608','to_page'=>'609'];$s=request('start',$r);
    ck($s['free_range']&&$s['pages']===606&&$s['unique']===6060&&$s['next_page']===608,'Migration retains confirmed prefix');
    ck(count(JPIODFW_ProductsModel::$offsets)===$n,'Start makes no provider request');
    $s=request('step',$r+['expected_page'=>'608']);ck($s['pages']===607&&$s['unique']===6070&&$s['last_page']===608&&$s['next_page']===609,'Coverage independent of offset');
    request('pause',$r);
    $r2=['from_page'=>'900','to_page'=>'901'];$s=request('start',$r2);
    ck($s['pages']===607&&$s['next_page']===900,'Paused range editable');
    $GLOBALS['checkpoint']['at']=0;
    $s=request('step',$r2+['expected_page'=>'900']);ck($s['pages']===608&&$s['unique']===6080&&$s['last_page']===900,'Nonconsecutive range');
    $GLOBALS['checkpoint']['at']=0;JPIODFW_ProductsModel::$failure='No se pudo consultar el catálogo.';
    request('step',$r2+['expected_page'=>'901'],false);
    $s=request('status');ck($s['blocked_pages']===[607,901]&&$s['editable_range']&&$s['pages']===608,'Second gap retained');
    request('start',['from_page'=>'900','to_page'=>'902'],false);
    JPIODFW_ProductsModel::$failure=null;$GLOBALS['checkpoint']['at']=0;
    $r3=['from_page'=>'608','to_page'=>'608'];request('start',$r3);
    $s=request('step',$r3+['expected_page'=>'608']);ck($s['pages']===608&&$s['unique']===6080&&$s['state']==='done','Repeated confirmed page does not inflate totals');
    ck(array_slice(JPIODFW_ProductsModel::$offsets,$n)===[6070,8990,9000,6070],'Only selected offsets');
    $GLOBALS['checkpoint']['at']=0;
    $r4=['from_page'=>'902','to_page'=>'902'];request('start',$r4);
    JPIODFW_ProductsModel::$failure='Consulta de catálogo rechazada (HTTP 429).';
    request('step',$r4+['expected_page'=>'902'],false);
    ck(!request('status')['editable_range'],'Quota rejection stops other ranges');
    request('start',['from_page'=>'903','to_page'=>'903'],false);
    ck(array_slice(JPIODFW_ProductsModel::$offsets,$n)===[6070,8990,9000,6070,9010],'No request after quota rejection');
    // Deferred staging: synthetic page 607, never a live provider or deployment grant.
    $stage=['grant'=>str_repeat('a',64),'captured_at'=>time(),'ids'=>array_map('strval',range(6061,6065)),'rows'=>[]];
    foreach($stage['ids'] as $id) $stage['rows'][]=['external_id'=>$id,'sku'=>'','title'=>'Synthetic','display_price'=>'','suggested_price'=>'','display_stock'=>'','category'=>'','warehouse'=>'','store'=>'bakata.store'];
    $pending=checkpoint(606,1000,'reserved')+['attempt_phase'=>'provider-unconfirmed','provider_failure'=>'transport','split_stage'=>$stage];
    $GLOBALS['checkpoint']=$pending;JPIODFW_ProductsModel::$failure=null;
    $n=count(JPIODFW_ProductsModel::$offsets);$writes=count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes);
    ck(!request('status')['editable_range'],'Deferral denied by default');
    request('start',['from_page'=>'608','to_page'=>'609'],false);
    ck($GLOBALS['checkpoint']===$pending,'Unapproved deferral preserves original');
    define('BAKATA_DROPI_CATALOG_DEFER_SPLIT_AUTHORIZED',['page'=>607,'expires_at'=>time()+600,'checkpoint_sha256'=>hash('sha256',serialize($pending))]);
    $GLOBALS['checkpoint']['provider_failure']='http-429';
    ck(!request('status')['editable_range'],'Quota still blocks deferral');
    request('start',['from_page'=>'608','to_page'=>'609'],false);
    $GLOBALS['checkpoint']=$pending;$GLOBALS['checkpoint']['at']=1;
    ck(!request('status')['editable_range'],'Grant rejects changed checkpoint');
    request('start',['from_page'=>'608','to_page'=>'609'],false);
    $GLOBALS['checkpoint']=$pending;
    $s=request('status');ck($s['editable_range']&&$s['staged_count']===5&&$s['blocked_pages']===[607]&&$GLOBALS['checkpoint']===$pending,'Reviewed deferral status is read-only');
    request('start',['from_page'=>'607','to_page'=>'609'],false);
    $r=['from_page'=>'608','to_page'=>'609'];$s=request('start',$r);
    $deferred=$GLOBALS['checkpoint']['deferred_split'];
    ck($deferred===['page'=>607,'prior_id'=>6060,'stage'=>$stage]&&$s['staged_count']===5&&$s['pages']===606&&$s['unique']===6060,'Exact half preserved, not counted');
    ck(count(JPIODFW_ProductsModel::$offsets)===$n&&count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes)===$writes,'Deferral itself has zero provider and archive I/O');
    request('recover',['expected_page'=>'607','confirm'=>'split-2'],false);
    $s=request('step',$r+['expected_page'=>'608']);
    ck($s['pages']===607&&$s['unique']===6070&&$s['blocked_pages']===[607]&&$s['staged_count']===5&&$GLOBALS['checkpoint']['deferred_split']===$deferred,'Progress preserves deferred half');
    request('pause',$r);
    request('start',['from_page'=>'607','to_page'=>'607'],false);
    $r=['from_page'=>'900','to_page'=>'900'];request('start',$r);$GLOBALS['checkpoint']['at']=0;
    $s=request('step',$r+['expected_page'=>'900']);
    ck($s['pages']===608&&$s['staged_count']===5&&$GLOBALS['checkpoint']['deferred_split']===$deferred,'Later range preserves original half');
    ck(array_slice(JPIODFW_ProductsModel::$offsets,$n)===[6070,8990],'No blocked offset queried');
    $saved=$GLOBALS['checkpoint'];$GLOBALS['checkpoint']['deferred_split']['stage']['rows'][0]['store']='wrong';
    request('status',[],false);
    $GLOBALS['checkpoint']=$saved;unset($GLOBALS['checkpoint']['blocked'][607]);
    request('status',[],false);
    $GLOBALS['checkpoint']=$saved;
    // Each sanitized provider message keeps its exact finite diagnostic code.
    foreach (['No se pudo consultar el catálogo.'=>'transport',
        'Integración de catálogo no disponible.'=>'integration',
        'Respuesta de catálogo no válida.'=>'invalid-response',
        'Consulta de catálogo rechazada (HTTP 503).'=>'http-503'] as $providerMessage=>$expectedCode) {
        $GLOBALS['checkpoint']=$failed;JPIODFW_ProductsModel::$failure=$providerMessage;
        request('recover',['expected_page'=>'3','confirm'=>'split-1'],false);
        ck(request('status')['provider_failure']===$expectedCode,'Provider diagnostic '.$expectedCode);
        ck($GLOBALS['checkpoint']['provider_failure']===$expectedCode,'Durable provider diagnostic '.$expectedCode);
    }
    $GLOBALS['checkpoint']=$saved;
    echo "Session catalog pilot range, diagnostic, manual, split and deferred recovery tests PASS\n";
}
