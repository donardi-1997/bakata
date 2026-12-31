<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence {
    // Faithful enough to VisibleCatalogPanel: second-precision observed_at, identity, digest,
    // PK replay/conflict and all-or-nothing failure.
    final class VisibleCatalogPanel {
        public static array $rows=[];
        public static array $writes=[];
        public static array $observed=[];
        public static array $decodes=[];
        public static array $results=[];
        public static bool $fail=false;
        public static int $forceCount=-1;
        public static array $archive=[];
        public static array $archiveCorrupt=[];
        public static int $archiveLookups=0;
        public static function archivedCandidateRow(string $externalId): ?array {
            ++self::$archiveLookups;
            if(in_array($externalId,self::$archiveCorrupt,true))throw new \RuntimeException('Archive digest');
            return self::$archive[$externalId]??null;
        }
        public static function decode(string $json,int $now): array {
            $data=json_decode($json,true,12,JSON_THROW_ON_ERROR);
            $at=$data['captured_at']??null;
            if (!is_string($at)||preg_match('/\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.000Z\z/D',$at)!==1) throw new \InvalidArgumentException('Time');
            $dt=\DateTimeImmutable::createFromFormat('!Y-m-d\TH:i:s.v\Z',$at,new \DateTimeZone('UTC'));
            if (!$dt||$dt->format('Y-m-d\TH:i:s.v\Z')!==$at||$dt->getTimestamp()>$now+300) throw new \InvalidArgumentException('Time');
            $out=[];
            foreach ($data['rows'] as $row) {
                if (!is_array($row)||!isset($row['external_id'],$row['store'])) throw new \InvalidArgumentException('Fields');
                $identity=hash('sha256',json_encode([$row['store'],(string)$row['external_id']],JSON_THROW_ON_ERROR));
                foreach (['display_price','suggested_price','display_stock'] as $f) {
                    $v=$row[$f]??'';
                    if ($v!==''&&(!is_string($v)||preg_match('/\A[0-9]{1,12}\z/D',$v)!==1)) throw new \InvalidArgumentException('Number');
                }
                $payload=json_encode($row,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE);
                $out[]=['identity'=>$identity,'observed_at'=>$at,'payload'=>$payload,'digest'=>hash('sha256',$payload)];
            }
            self::$decodes[]=$at;
            return $out;
        }
        public static function persist(array $rows,int $owner): array {
            if (self::$fail) throw new \RuntimeException('Synthetic archive failure');
            $prior=self::$rows;
            try {
                $inserted=0;$replayed=0;
                foreach ($rows as $r) {
                    $key=$r['identity'].'|'.$r['observed_at'];
                    if (isset(self::$rows[$key])) {
                        if (!hash_equals(self::$rows[$key],$r['digest'])) throw new \InvalidArgumentException('Conflict');
                        ++$replayed;continue;
                    }
                    self::$rows[$key]=$r['digest'];++$inserted;
                }
            } catch (\Throwable $e) { self::$rows=$prior; throw $e; }
            if (self::$forceCount>=0) return ['inserted'=>self::$forceCount,'replayed'=>0];
            self::$writes[]=array_map(static fn($r)=>json_decode($r['payload'],true)['external_id'],$rows);
            foreach ($rows as $r) self::$observed[]=$r['observed_at'];
            return self::$results[]=['inserted'=>$inserted,'replayed'=>$replayed];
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
        if (isset($GLOBALS['fail_save_at'])) {
            if ($GLOBALS['fail_save_at']<=1) { unset($GLOBALS['fail_save_at']); return false; }
            --$GLOBALS['fail_save_at'];
        }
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
        public static bool $lockAvailable=true;
        public static ?int $loseLockAt=null;
        private static int $used=0;
        public static function reset(): void {self::$lockAvailable=true;self::$loseLockAt=null;self::$used=0;}
        public function prepare($query,...$args): string {return $query;}
        public function get_var($query): ?string {
            if (str_contains($query,'GET_LOCK')) return self::$lockAvailable?'1':'0';
            if (str_contains($query,'IS_USED_LOCK')) {
                ++self::$used;
                if (self::$loseLockAt!==null&&self::$used>=self::$loseLockAt) return '0';
                return '1';
            }
            return '1';
        }
    }
    final class JPIODFW_ProductsModel {
        public static array $offsets=[];
        public static array $sizes=[];
        public static ?string $failure=null;
        public static bool $fail=false;
        public static bool $bad_projection=false;
        public static ?int $modeCount=null;
        public static ?int $modeStart=null;
        public static ?array $modeIds=null;
        public static bool $modeEmptySuccess=false;
        public static function resetModes(): void {self::$modeCount=null;self::$modeStart=null;self::$modeIds=null;self::$modeEmptySuccess=false;}
        public static function GetInstance(): self {return new self();}
        public function getProducts(...$args): array|string {
            self::$offsets[]=$args[1];self::$sizes[]=$args[0];
            if(self::$failure!==null)return self::$failure;
            if(self::$fail)return ['isSuccess'=>false];
            if(self::$bad_projection)return ['isSuccess'=>true,'objects'=>[(object)['id'=>'1']]];
            if(self::$modeEmptySuccess)return ['isSuccess'=>true,'objects'=>[]];
            $ids=self::$modeIds;
            if($ids===null){$count=self::$modeCount??$args[0];$start=self::$modeStart??$args[1]+1;$ids=[];for($i=0;$i<$count;$i++)$ids[]=(string)($start+$i);}
            $rows=[];
            foreach($ids as $id)$rows[]=(object)['id'=>$id,'name'=>'Synthetic','store'=>(object)['id'=>2,'store'=>'bakata.store']];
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
    // ---- Deferred completion harness: each grant variant runs in its own process (constants are immutable).
    function completionRow(string $id): array {
        return ['external_id'=>$id,'sku'=>'','title'=>'Synthetic','display_price'=>'','suggested_price'=>'','display_stock'=>'','category'=>'','warehouse'=>'','store'=>'bakata.store'];
    }
    function completionHalf(array $ids,?int $at=null): array {
        $rows=[];foreach($ids as $id)$rows[]=completionRow((string)$id);
        return ['grant'=>str_repeat('a',64),'captured_at'=>$at??time()-600,'ids'=>array_map('strval',$ids),'rows'=>$rows];
    }
    function completionBase(): array {
        return ['version'=>2,'owner'=>1,'target_pages'=>1000,'pages'=>606,
            'ids'=>array_map('strval',range(1,6060)),'at'=>0,'covered'=>range(1,606),
            'blocked'=>[607=>['phase'=>'provider-unconfirmed','code'=>'transport','at'=>1]],
            'last_page'=>606,'state'=>'ready','range_start'=>608,'range_end'=>1000,'cursor'=>608,'paused'=>false,
            'deferred_split'=>['page'=>607,'prior_id'=>6060,'stage'=>completionHalf(range(6061,6065))]];
    }
    function resetCompletionGlobals(?array $checkpoint): void {
        $GLOBALS['checkpoint']=$checkpoint;
        JPIODFW_ProductsModel::$offsets=[];JPIODFW_ProductsModel::$sizes=[];
        JPIODFW_ProductsModel::$failure=null;JPIODFW_ProductsModel::$fail=false;JPIODFW_ProductsModel::$bad_projection=false;
        JPIODFW_ProductsModel::resetModes();
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$rows=[];
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$writes=[];
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$observed=[];
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$decodes=[];
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$results=[];
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$fail=false;
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$forceCount=-1;
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$archive=[];
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveCorrupt=[];
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups=0;
        Database::reset();
        unset($GLOBALS['fail_save_at'],$GLOBALS['fail_commit']);
    }
    function defineCompletionGrant(array $s,array $overrides=[],array $unset=[]): array {
        $g=array_merge(['page'=>607,'expires_at'=>time()+600,'checkpoint_sha256'=>hash('sha256',serialize($s)),'transport_verified'=>true],$overrides);
        foreach($unset as $key)unset($g[$key]);
        define('BAKATA_DROPI_CATALOG_DEFERRED_COMPLETION',$g);
        return $g;
    }
    function completionRecover(bool $ok=true,array $extra=[]): array {
        return request('recover',array_merge(['expected_page'=>'607','confirm'=>'deferred-607'],$extra),$ok);
    }
    function completionAttemptSetup(string $phase,?string $code=null,bool $second=true): array {
        $base=completionBase();
        $g=defineCompletionGrant($base);
        $attempt=['grant'=>hash('sha256',serialize($g)),'deferred_sha256'=>hash('sha256',serialize($base['deferred_split'])),
            'phase'=>$phase,'started_at'=>time()-60,'code'=>$code,'second'=>null];
        if($second){$half=completionHalf(range(6066,6070));$half['grant']=$attempt['grant'];$attempt['second']=$half;}
        $s=$base;$s['deferred_attempt']=$attempt;
        resetCompletionGlobals($s);
        return $s;
    }
    function completionGrantScenario(string $variant): void {
        $base=completionBase();resetCompletionGlobals($base);
        $g=['page'=>607,'expires_at'=>time()+600,'checkpoint_sha256'=>hash('sha256',serialize($base)),'transport_verified'=>true];
        $expect=false;$recover=false;
        switch($variant){
            case 'no_grant': break;
            case 'transport_false': $g['transport_verified']=false;break;
            case 'transport_int': $g['transport_verified']=1;break;
            case 'transport_string': $g['transport_verified']='true';break;
            case 'transport_null': $g['transport_verified']=null;break;
            case 'transport_missing': unset($g['transport_verified']);break;
            case 'not_array': $g='grant';break;
            case 'extra_key': $g['extra']=1;break;
            case 'page_string': $g['page']='607';break;
            case 'page_wrong': $g['page']=608;break;
            case 'expires_string': $g['expires_at']=(string)(time()+600);break;
            case 'expires_float': $g['expires_at']=(float)(time()+600);break;
            case 'expires_now': $g['expires_at']=time();break;
            case 'expires_max': $g['expires_at']=time()+86400;$expect=true;$recover=true;break;
            case 'expires_over': $g['expires_at']=time()+86401;break;
            case 'hash_upper': $g['checkpoint_sha256']=strtoupper(hash('sha256',serialize($base)));break;
            case 'expired': $g['expires_at']=time()-1;break;
            default: throw new \RuntimeException('Unknown grant variant '.$variant);
        }
        if($variant!=='no_grant')define('BAKATA_DROPI_CATALOG_DEFERRED_COMPLETION',$g);
        $status=request('status');
        ck($status['can_complete']===$expect,'can_complete '.$variant);
        ck($status['complete_page']===607,'complete_page '.$variant);
        $calls=count(JPIODFW_ProductsModel::$offsets);$writes=count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes);
        completionRecover($recover);
        if($recover){
            ck(count(JPIODFW_ProductsModel::$offsets)===$calls+1,'One read '.$variant);
            ck($GLOBALS['checkpoint']['pages']===607&&!isset($GLOBALS['checkpoint']['deferred_split'],$GLOBALS['checkpoint']['deferred_attempt']),'Closed '.$variant);
        }else{
            ck(count(JPIODFW_ProductsModel::$offsets)===$calls&&count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes)===$writes,'No I/O '.$variant);
            ck($GLOBALS['checkpoint']===$base,'Unchanged '.$variant);
        }
    }
    function completionSplitScenario(string $variant): void {
        $base=completionBase();
        $split=['page'=>607,'expires_at'=>time()+600,'checkpoint_sha256'=>str_repeat('b',64)];
        $base['deferred_split']['stage']['grant']=$variant==='mismatch'?str_repeat('c',64):hash('sha256',serialize($split));
        if($variant==='expired')$split['expires_at']=time()-1;
        resetCompletionGlobals($base);
        define('BAKATA_DROPI_CATALOG_SPLIT_RECOVERY',$split);
        defineCompletionGrant($base);
        $expect=$variant!=='live';
        ck(request('status')['can_complete']===$expect,'split '.$variant);
        if(!$expect){$calls=count(JPIODFW_ProductsModel::$offsets);completionRecover(false);ck(count(JPIODFW_ProductsModel::$offsets)===$calls,'split no read');}
    }
    function completionRejectNewGrant(string $phase): void {
        $base=completionBase();
        $attempt=['grant'=>str_repeat('e',64),'deferred_sha256'=>hash('sha256',serialize($base['deferred_split'])),
            'phase'=>$phase,'started_at'=>time()-60,'code'=>null,'second'=>null];
        $half=completionHalf(range(6066,6070));$half['grant']=$attempt['grant'];$attempt['second']=$half;
        $s=$base;$s['deferred_attempt']=$attempt;
        resetCompletionGlobals($s);
        defineCompletionGrant($s);
        ck(!request('status')['can_complete'],'new grant rejected '.$phase);
        completionRecover(false);
        ck(JPIODFW_ProductsModel::$offsets===[]&&$GLOBALS['checkpoint']['deferred_attempt']['second']===$half,'no read, half untouched '.$phase);
    }
    function completionHappy(): void {
        $base=completionBase();resetCompletionGlobals($base);defineCompletionGrant($base);
        $res=completionRecover(true);
        ck(JPIODFW_ProductsModel::$offsets===[6065]&&JPIODFW_ProductsModel::$sizes===[5],'Exact second-half read');
        ck(count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes)===1&&count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes[0])===10,'Single ten-row batch');
        ck($res['pages']===607&&$res['unique']===6070&&!$res['can_complete']&&$res['staged_count']===0,'Closed status');
        $c=$GLOBALS['checkpoint'];
        ck($c['pages']===607&&$c['covered']===range(1,607)&&!isset($c['blocked'][607],$c['deferred_split'],$c['deferred_attempt']),'Atomic close');
        ck($c['cursor']===608&&$c['range_start']===608&&$c['range_end']===1000&&$c['paused']===false,'Range untouched');
        $calls=count(JPIODFW_ProductsModel::$offsets);
        completionRecover(false);
        ck(count(JPIODFW_ProductsModel::$offsets)===$calls,'Grant inert after close');
    }
    function completionProviderFailure(): void {
        $base=completionBase();resetCompletionGlobals($base);defineCompletionGrant($base);
        JPIODFW_ProductsModel::$failure='No se pudo consultar el catálogo.';
        completionRecover(false);
        $a=$GLOBALS['checkpoint']['deferred_attempt'];
        ck($a['phase']==='provider-unconfirmed'&&$a['code']==='transport'&&$a['second']===null,'Durable provider code');
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[]&&$GLOBALS['checkpoint']['pages']===606,'No archive or progress');
        $calls=count(JPIODFW_ProductsModel::$offsets);
        completionRecover(false);
        ck(count(JPIODFW_ProductsModel::$offsets)===$calls,'Same grant never retries');
    }
    function completionRestartAfterFailure(): void {
        $s=completionBase();
        $s['deferred_attempt']=['grant'=>str_repeat('d',64),'deferred_sha256'=>hash('sha256',serialize($s['deferred_split'])),
            'phase'=>'provider-unconfirmed','started_at'=>time()-60,'code'=>'transport','second'=>null];
        resetCompletionGlobals($s);
        $g=defineCompletionGrant($s);
        $GLOBALS['fail_save_at']=2;
        completionRecover(false);
        $a=$GLOBALS['checkpoint']['deferred_attempt'];
        ck($a['grant']===hash('sha256',serialize($g))&&$a['code']===null&&$a['phase']==='provider-unconfirmed','Attempt fully replaced');
        ck(count(JPIODFW_ProductsModel::$offsets)===1,'Exactly one new read');
    }
    function completionSameGrantProviderNull(): void {
        $s=completionAttemptSetup('provider-unconfirmed',null,false);
        ck(!request('status')['can_complete'],'Same grant not eligible');
        $calls=count(JPIODFW_ProductsModel::$offsets);
        completionRecover(false);
        ck(count(JPIODFW_ProductsModel::$offsets)===$calls&&$GLOBALS['checkpoint']===$s,'No read, unchanged');
    }
    function completionStopCodes(): void {
        $base=completionBase();
        $base['covered']=range(1,606);$base['pages']=606;$base['cursor']=609;
        $base['blocked'][608]=['phase'=>'provider-unconfirmed','code'=>'http-429','at'=>1];
        resetCompletionGlobals($base);defineCompletionGrant($base);
        ck(!request('status')['can_complete'],'Blocked stop code denies');
        $calls=count(JPIODFW_ProductsModel::$offsets);
        completionRecover(false);
        ck(count(JPIODFW_ProductsModel::$offsets)===$calls,'No read on stop code');
    }
    function completionStopAttempt(): void {
        $s=completionBase();
        $s['deferred_attempt']=['grant'=>str_repeat('d',64),'deferred_sha256'=>hash('sha256',serialize($s['deferred_split'])),
            'phase'=>'provider-unconfirmed','started_at'=>time()-60,'code'=>'http-429','second'=>null];
        resetCompletionGlobals($s);defineCompletionGrant($s);
        ck(!request('status')['can_complete'],'Prior stop code denies restart');
        completionRecover(false);
        ck(JPIODFW_ProductsModel::$offsets===[],'No read after prior stop');
    }
    function completionCrashScenario(string $variant): void {
        $base=completionBase();resetCompletionGlobals($base);defineCompletionGrant($base);
        if($variant==='persist') \Bakata\Core\Intelligence\VisibleCatalogPanel::$fail=true;
        else $GLOBALS['fail_save_at']=['first-save'=>1,'second-save'=>2,'advance-archive'=>3,'advance-checkpoint'=>4,'close'=>5][$variant];
        completionRecover(false);
        $a=$GLOBALS['checkpoint']['deferred_attempt']??null;
        $writes=count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes);
        if($variant!=='first-save')ck(isset($GLOBALS['checkpoint']['blocked'][607]),'Page stays blocked during attempt');
        if($variant==='first-save')ck($a===null&&JPIODFW_ProductsModel::$offsets===[]&&$writes===0,'First save not applied');
        elseif($variant==='second-save')ck($a['phase']==='provider-unconfirmed'&&$a['code']===null&&$a['second']===null&&count(JPIODFW_ProductsModel::$offsets)===1&&$writes===0,'Second half not durable');
        elseif($variant==='advance-archive')ck($a['phase']==='projection-unconfirmed'&&$a['second']!==null&&$writes===0,'Projection durable');
        elseif($variant==='persist')ck($a['phase']==='archive-unconfirmed'&&$writes===0,'Persist failed in archive phase');
        elseif($variant==='advance-checkpoint')ck($a['phase']==='archive-unconfirmed'&&$writes===1,'Archive written, advance failed');
        elseif($variant==='close')ck($a['phase']==='checkpoint-unconfirmed'&&$writes===1,'Close not applied');
    }
    function completionResumeScenario(string $variant): void {
        $base=completionBase();resetCompletionGlobals($base);defineCompletionGrant($base);
        $GLOBALS['fail_save_at']=['projection'=>3,'archive'=>4,'checkpoint'=>5][$variant];
        completionRecover(false);
        $phase=['projection'=>'projection-unconfirmed','archive'=>'archive-unconfirmed','checkpoint'=>'checkpoint-unconfirmed'][$variant];
        ck($GLOBALS['checkpoint']['deferred_attempt']['phase']===$phase,'Crash phase '.$variant);
        $expected=[];
        foreach([$GLOBALS['checkpoint']['deferred_split']['stage']['captured_at'],$GLOBALS['checkpoint']['deferred_attempt']['second']['captured_at']] as $at)$expected[]=gmdate('Y-m-d\TH:i:s',$at).'.000Z';
        $GLOBALS['checkpoint']['at']=0;
        $calls=count(JPIODFW_ProductsModel::$offsets);$rows=count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$rows);
        $observed=count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$observed);
        $res=completionRecover(true);
        ck(count(JPIODFW_ProductsModel::$offsets)===$calls,'Resume without read '.$variant);
        ck($res['pages']===607,'Closed on resume '.$variant);
        foreach(array_slice(\Bakata\Core\Intelligence\VisibleCatalogPanel::$observed,$observed) as $at)ck(in_array($at,$expected,true),'Stored capture time only');
        $result=end(\Bakata\Core\Intelligence\VisibleCatalogPanel::$results);
        if($variant==='projection')ck($result===['inserted'=>10,'replayed'=>0],'First archive on resume');
        else {
            ck($result===['inserted'=>0,'replayed'=>10],'Pure replay '.$variant);
            ck(count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$rows)===$rows,'No extra observations '.$variant);
        }
    }
    function completionPersistConflict(): void {
        $base=completionBase();resetCompletionGlobals($base);defineCompletionGrant($base);
        $row=$base['deferred_split']['stage']['rows'][0];
        $identity=hash('sha256',json_encode([$row['store'],(string)$row['external_id']],JSON_THROW_ON_ERROR));
        $at=gmdate('Y-m-d\TH:i:s',$base['deferred_split']['stage']['captured_at']).'.000Z';
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$rows[$identity.'|'.$at]=str_repeat('f',64);
        completionRecover(false);
        ck(($GLOBALS['checkpoint']['deferred_attempt']['phase']??null)==='archive-unconfirmed','Conflict stays in archive phase');
        ck($GLOBALS['checkpoint']['pages']===606,'Conflict does not advance');
        ck(array_keys(\Bakata\Core\Intelligence\VisibleCatalogPanel::$rows)===[$identity.'|'.$at],'No inserted prefix after half-one conflict');
        $GLOBALS['checkpoint']['at']=0;
        completionRecover(false);
        ck($GLOBALS['checkpoint']['pages']===606,'Repeated conflict does not close');
    }
    function completionPersistConflictSecond(): void {
        // Conflict on the durable second half: the fake must roll back like the real transaction.
        $base=completionBase();resetCompletionGlobals($base);defineCompletionGrant($base);
        $GLOBALS['fail_save_at']=3;
        completionRecover(false);
        $second=$GLOBALS['checkpoint']['deferred_attempt']['second']??null;
        ck(($GLOBALS['checkpoint']['deferred_attempt']['phase']??null)==='projection-unconfirmed'&&$second!==null,'Second half durable before archive');
        $identity=hash('sha256',json_encode(['bakata.store','6066'],JSON_THROW_ON_ERROR));
        $at=gmdate('Y-m-d\TH:i:s',$second['captured_at']).'.000Z';
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$rows[$identity.'|'.$at]=str_repeat('f',64);
        $GLOBALS['checkpoint']['at']=0;
        completionRecover(false);
        ck(($GLOBALS['checkpoint']['deferred_attempt']['phase']??null)==='archive-unconfirmed','Second-half conflict stays in archive');
        ck($GLOBALS['checkpoint']['pages']===606,'Second-half conflict does not advance');
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[],'Second-half conflict records no write');
        ck(array_keys(\Bakata\Core\Intelligence\VisibleCatalogPanel::$rows)===[$identity.'|'.$at],'No inserted prefix after half-two conflict');
        $GLOBALS['checkpoint']['at']=0;
        completionRecover(false);
        ck($GLOBALS['checkpoint']['pages']===606,'Repeated second-half conflict does not close');
    }
    function completionNoAdvanceWithoutTen(): void {
        $base=completionBase();resetCompletionGlobals($base);defineCompletionGrant($base);
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$forceCount=9;
        completionRecover(false);
        ck($GLOBALS['checkpoint']['pages']===606&&($GLOBALS['checkpoint']['deferred_attempt']['phase']??null)==='archive-unconfirmed','Exact count gate');
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$forceCount=-1;$GLOBALS['checkpoint']['at']=0;
        ck(completionRecover(true)['pages']===607,'Closes when count is exact');
    }
    function completionBadSecondHalf(string $variant): void {
        $base=completionBase();resetCompletionGlobals($base);defineCompletionGrant($base);
        if($variant==='short')JPIODFW_ProductsModel::$modeCount=4;
        elseif($variant==='six')JPIODFW_ProductsModel::$modeCount=6;
        elseif($variant==='zero')JPIODFW_ProductsModel::$modeEmptySuccess=true;
        elseif($variant==='equal-last')JPIODFW_ProductsModel::$modeIds=['6065','6066','6067','6068','6069'];
        completionRecover(false);
        $a=$GLOBALS['checkpoint']['deferred_attempt'];
        ck($a['phase']==='provider-unconfirmed'&&$a['code']===null&&$a['second']===null,'No durable second half '.$variant);
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[]&&$GLOBALS['checkpoint']['pages']===606&&isset($GLOBALS['checkpoint']['deferred_split']),'No archive or progress '.$variant);
    }
    function completionSemanticTamper(): void {
        $base=completionBase();$base['deferred_split']['stage']['rows'][0]['display_price']='abc';
        resetCompletionGlobals($base);defineCompletionGrant($base);
        ck(request('status')['can_complete'],'Shape validation admits tampered row');
        completionRecover(false);
        ck(($GLOBALS['checkpoint']['deferred_attempt']['phase']??null)==='archive-unconfirmed','Archive decode rejects');
        ck($GLOBALS['checkpoint']['pages']===606,'No close after semantic tamper');
    }
    function completionUnionOverlap(): void {
        $s=completionBase();
        $s['ids']=array_map('strval',array_merge(range(1,6060),range(6066,6070)));sort($s['ids'],SORT_NUMERIC);
        $before=count($s['ids']);
        resetCompletionGlobals($s);defineCompletionGrant($s);
        $res=completionRecover(true);
        ck($res['pages']===607&&count($GLOBALS['checkpoint']['ids'])===$before+5,'Accepted smaller union gain');
    }
    function completionLaterRange(): void {
        $s=completionBase();
        $s['covered']=array_merge(range(1,606),[608]);sort($s['covered'],SORT_NUMERIC);
        $s['pages']=607;$s['cursor']=609;$s['last_page']=608;
        resetCompletionGlobals($s);defineCompletionGrant($s);
        $res=completionRecover(true);
        ck($res['pages']===608&&$GLOBALS['checkpoint']['cursor']===609,'Pages derive from coverage; cursor untouched');
    }
    function completionManualReconciliation(): void {
        $s=completionBase();resetCompletionGlobals($s);
        $manualAt='2026-12-11T23:18:43.896Z';
        $manualIds=['6061','98253','98259','98260','98269','98273','98274','98276','98279','98286'];
        foreach($manualIds as $i=>$id){
            $identity=hash('sha256',json_encode(['bakata.store',(string)$id],JSON_THROW_ON_ERROR));
            \Bakata\Core\Intelligence\VisibleCatalogPanel::$rows[$identity.'|'.$manualAt]=hash('sha256','manual'.$i);
        }
        defineCompletionGrant($s);
        completionRecover(true);
        ck(count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$rows)===20,'Ten manual plus ten batch');
        $byIdentity=[];
        foreach(array_keys(\Bakata\Core\Intelligence\VisibleCatalogPanel::$rows) as $key){[$identity,$at]=explode('|',$key,2);$byIdentity[$identity][$at]=true;}
        $overlap=hash('sha256',json_encode(['bakata.store','6061'],JSON_THROW_ON_ERROR));
        ck(count($byIdentity[$overlap])===2,'Overlap is a new observation, manual kept');
        foreach($manualIds as $i=>$id){
            $identity=hash('sha256',json_encode(['bakata.store',(string)$id],JSON_THROW_ON_ERROR));
            ck((\Bakata\Core\Intelligence\VisibleCatalogPanel::$rows[$identity.'|'.$manualAt]??null)===hash('sha256','manual'.$i),'Manual row intact');
        }
    }
    function completionInterleaving(): void {
        $base=completionBase();resetCompletionGlobals($base);defineCompletionGrant($base);
        $GLOBALS['fail_save_at']=3;
        completionRecover(false);
        ck(($GLOBALS['checkpoint']['deferred_attempt']['phase']??null)==='projection-unconfirmed','Projection durable');
        $deferred=serialize($GLOBALS['checkpoint']['deferred_split']);
        $second=$GLOBALS['checkpoint']['deferred_attempt']['second'];
        $GLOBALS['checkpoint']['at']=0;
        request('step',['from_page'=>'608','to_page'=>'1000','expected_page'=>'608']);
        ck($GLOBALS['checkpoint']['cursor']===609,'Interleaved range advanced');
        ck(serialize($GLOBALS['checkpoint']['deferred_split'])===$deferred&&$GLOBALS['checkpoint']['deferred_attempt']['second']===$second,'Attempt survives step');
        $GLOBALS['checkpoint']['at']=0;
        $res=completionRecover(true);
        ck($res['pages']===608&&$GLOBALS['checkpoint']['cursor']===609,'Close after interleaving');
    }
    function completionConfirmations(): void {
        $base=completionBase();resetCompletionGlobals($base);defineCompletionGrant($base);
        foreach([['expected_page'=>'608','confirm'=>'deferred-607'],['expected_page'=>'607','confirm'=>'wrong']] as $extra){
            completionRecover(false,$extra);
            ck($GLOBALS['checkpoint']===$base&&JPIODFW_ProductsModel::$offsets===[],'Confirmation rejects before I/O');
        }
        request('recover',['confirm'=>'deferred-607'],false);
        ck($GLOBALS['checkpoint']===$base&&JPIODFW_ProductsModel::$offsets===[],'Missing page rejects before I/O');
    }
    function completionExpiredMidAttempt(): void {
        $base=completionBase();
        $attempt=['grant'=>str_repeat('e',64),'deferred_sha256'=>hash('sha256',serialize($base['deferred_split'])),
            'phase'=>'archive-unconfirmed','started_at'=>time()-60,'code'=>null,'second'=>completionHalf(range(6066,6070))];
        $attempt['second']['grant']=$attempt['grant'];
        $s=$base;$s['deferred_attempt']=$attempt;
        resetCompletionGlobals($s);
        defineCompletionGrant($s,['expires_at'=>time()-1]);
        ck(!request('status')['can_complete'],'Expired mid-attempt is terminal');
        completionRecover(false);
        ck($GLOBALS['checkpoint']['deferred_attempt']['second']===$attempt['second'],'Second half preserved');
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[],'No archive on expired resume');
    }
    function completionLocks(): void {
        $base=completionBase();resetCompletionGlobals($base);defineCompletionGrant($base);
        Database::$lockAvailable=false;
        completionRecover(false);
        ck($GLOBALS['checkpoint']===$base&&JPIODFW_ProductsModel::$offsets===[],'Busy lock creates nothing');
        Database::$lockAvailable=true;
        $s=completionAttemptSetup('projection-unconfirmed');
        Database::$loseLockAt=1;
        $GLOBALS['checkpoint']['at']=0;
        completionRecover(false);
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[]&&$GLOBALS['checkpoint']['deferred_attempt']['phase']==='projection-unconfirmed','Lost lock stops before archive');
    }
    function completionValidationMatrix(): void {
        $base=completionBase();
        $attempt=['grant'=>str_repeat('e',64),'deferred_sha256'=>hash('sha256',serialize($base['deferred_split'])),
            'phase'=>'projection-unconfirmed','started_at'=>time()-60,'code'=>null,'second'=>completionHalf(range(6066,6070))];
        $attempt['second']['grant']=$attempt['grant'];
        $valid=$base;$valid['deferred_attempt']=$attempt;
        resetCompletionGlobals($valid);request('status');
        $mutations=[
            'projection_without_second'=>static function(array &$s): void {$s['deferred_attempt']['second']=null;},
            'provider_with_second'=>static function(array &$s): void {$s['deferred_attempt']['phase']='provider-unconfirmed';},
            'code_outside_provider'=>static function(array &$s): void {$s['deferred_attempt']['code']='transport';},
            'second_grant_mismatch'=>static function(array &$s): void {$s['deferred_attempt']['second']['grant']=str_repeat('f',64);},
            'started_future'=>static function(array &$s): void {$s['deferred_attempt']['started_at']=time()+3600;},
            'deferred_digest_mismatch'=>static function(array &$s): void {$s['deferred_attempt']['deferred_sha256']=str_repeat('f',64);},
        ];
        foreach($mutations as $name=>$mutate){$s=$valid;$mutate($s);resetCompletionGlobals($s);request('status',[],false);}
    }
    // ---- Deferred reconciliation harness: no provider read, archived second half.
    function reconciliationIds(): array {return ['98016','98017','98018','98101','98105','98167','98208','98225','98253','98259'];}
    function reconciliationBase(array $extraBlocked=[]): array {
        $ids=array_map('strval',range(1,6050));
        foreach(['98003','98004','98005','98007','98008','98009','98010','98011','98012','98015'] as $id)$ids[]=$id;
        $staged=reconciliationIds();$staged=array_slice($staged,0,5);
        $rows=[];foreach($staged as $id)$rows[]=completionRow($id);
        $blocked=[607=>['phase'=>'provider-unconfirmed','code'=>'transport','at'=>1]];
        foreach($extraBlocked as $page=>$failure)$blocked[$page]=$failure;
        return ['version'=>2,'owner'=>1,'target_pages'=>1000,'pages'=>606,
            'ids'=>$ids,'at'=>0,'covered'=>range(1,606),'blocked'=>$blocked,
            'last_page'=>606,'state'=>'ready','range_start'=>608,'range_end'=>1000,'cursor'=>608,'paused'=>false,
            'deferred_split'=>['page'=>607,'prior_id'=>98015,'stage'=>['grant'=>str_repeat('a',64),'captured_at'=>time()-600,'ids'=>$staged,'rows'=>$rows]]];
    }
    function defineReconciliationGrant(array $s,array $overrides=[],array $unset=[]): array {
        $ids=reconciliationIds();
        $g=array_merge(['page'=>607,'expires_at'=>time()+600,'checkpoint_sha256'=>hash('sha256',serialize($s)),'transport_verified'=>true,'candidate_ids'=>$ids],$overrides);
        foreach($unset as $key)unset($g[$key]);
        define('BAKATA_DROPI_CATALOG_DEFERRED_RECONCILIATION',$g);
        return $g;
    }
    function reconciliationArchiveFill(): void {
        foreach(array_slice(reconciliationIds(),5) as $id)\Bakata\Core\Intelligence\VisibleCatalogPanel::$archive[$id]=completionRow($id);
    }
    function reconciliationRecover(bool $ok=true,array $extra=[]): array {
        return request('recover',array_merge(['expected_page'=>'607','confirm'=>'deferred-607'],$extra),$ok);
    }
    function reconciliationGrantScenario(string $variant): void {
        $base=reconciliationBase();resetCompletionGlobals($base);
        $g=['page'=>607,'expires_at'=>time()+600,'checkpoint_sha256'=>hash('sha256',serialize($base)),'transport_verified'=>true,'candidate_ids'=>reconciliationIds()];
        $expect=false;$recover=false;
        switch($variant){
            case 'no_grant': break;
            case 'transport_false': $g['transport_verified']=false;break;
            case 'transport_int': $g['transport_verified']=1;break;
            case 'transport_string': $g['transport_verified']='true';break;
            case 'transport_null': $g['transport_verified']=null;break;
            case 'transport_missing': unset($g['transport_verified']);break;
            case 'not_array': $g='grant';break;
            case 'extra_key': $g['extra']=1;break;
            case 'page_string': $g['page']='607';break;
            case 'page_float': $g['page']=607.0;break;
            case 'page_wrong': $g['page']=608;break;
            case 'expires_string': $g['expires_at']=(string)(time()+600);break;
            case 'expires_float': $g['expires_at']=(float)(time()+600);break;
            case 'expires_bool': $g['expires_at']=true;break;
            case 'expires_now': $g['expires_at']=time();break;
            case 'expires_max': $g['expires_at']=time()+86400;$expect=true;$recover=true;break;
            case 'expires_over': $g['expires_at']=time()+86401;break;
            case 'hash_upper': $g['checkpoint_sha256']=strtoupper(hash('sha256',serialize($base)));break;
            case 'hash_null': $g['checkpoint_sha256']=null;break;
            case 'hash_int': $g['checkpoint_sha256']=607;break;
            case 'hash_other': $g['checkpoint_sha256']=str_repeat('b',64);break;
            case 'expired': $g['expires_at']=time()-1;break;
            case 'candidate_missing': unset($g['candidate_ids']);break;
            case 'candidate_not_array': $g['candidate_ids']='98016';break;
            case 'candidate_ints': $g['candidate_ids']=array_map('intval',reconciliationIds());break;
            case 'candidate_altered_variant': $g['candidate_ids'][9]='98260';break;
            case 'candidate_reordered': $tmp=$g['candidate_ids'][8];$g['candidate_ids'][8]=$g['candidate_ids'][9];$g['candidate_ids'][9]=$tmp;break;
            case 'candidate_short': $g['candidate_ids']=array_slice($g['candidate_ids'],0,9);break;
            case 'candidate_extra': $g['candidate_ids'][]='98260';break;
            case 'candidate_duplicate': $g['candidate_ids'][6]=$g['candidate_ids'][5];break;
            case 'candidate_below': $g['candidate_ids'][5]='98105';break;
            default: throw new \RuntimeException('Unknown reconciliation grant variant '.$variant);
        }
        if($variant!=='no_grant')define('BAKATA_DROPI_CATALOG_DEFERRED_RECONCILIATION',$g);
        $status=request('status');
        ck($status['can_complete']===$expect,'reconciliation can_complete '.$variant);
        ck($status['complete_page']===607,'reconciliation complete_page '.$variant);
        ck($GLOBALS['checkpoint']===$base,'status pure '.$variant);
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===0,'predicate does no archive I/O '.$variant);
        if($recover)reconciliationArchiveFill();
        reconciliationRecover($recover);
        if($recover){
            ck(JPIODFW_ProductsModel::$offsets===[], 'No provider read '.$variant);
            ck($GLOBALS['checkpoint']['pages']===607&&!isset($GLOBALS['checkpoint']['deferred_split'],$GLOBALS['checkpoint']['deferred_attempt']),'Closed '.$variant);
        }else{
            ck(JPIODFW_ProductsModel::$offsets===[],'No provider read on rejection '.$variant);
            ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===0,'No archive I/O on rejection '.$variant);
            ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[],'No archive write on rejection '.$variant);
            ck($GLOBALS['checkpoint']===$base,'Unchanged '.$variant);
        }
    }
    function reconciliationHappy(): void {
        $base=reconciliationBase();resetCompletionGlobals($base);reconciliationArchiveFill();defineReconciliationGrant($base);
        ck(request('status')['can_complete'],'Reconciliation eligible');
        ck($GLOBALS['checkpoint']===$base&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===0,'Status pure, no archive I/O');
        $res=reconciliationRecover(true);
        ck(JPIODFW_ProductsModel::$offsets===[]&&JPIODFW_ProductsModel::$sizes===[], 'No provider read');
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===5,'Five archived rows assembled');
        ck(count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes)===1&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes[0]===reconciliationIds(),'Single canonical ten-row batch');
        ck($res['pages']===607&&$res['unique']===6070&&!$res['can_complete']&&$res['staged_count']===0,'Closed status');
        $c=$GLOBALS['checkpoint'];
        ck($c['pages']===607&&$c['covered']===range(1,607)&&!isset($c['blocked'][607],$c['deferred_split'],$c['deferred_attempt']),'Atomic close');
        ck(count($c['ids'])===6070,'Union grew by exactly ten');
        foreach(reconciliationIds() as $id)ck(in_array($id,$c['ids'],true),'Candidate in union '.$id);
        ck($c['cursor']===608&&$c['range_start']===608&&$c['range_end']===1000&&$c['paused']===false&&$c['last_page']===607,'Range untouched');
        $lookups=\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups;
        reconciliationRecover(false);
        ck(JPIODFW_ProductsModel::$offsets===[]&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===$lookups,'Grant inert after close');
    }
    function reconciliationOverlapScenario(string $variant): void {
        $base=reconciliationBase();
        $base['ids'][]=$variant==='tail'?'98016':'98259';sort($base['ids'],SORT_NUMERIC);
        resetCompletionGlobals($base);reconciliationArchiveFill();defineReconciliationGrant($base);
        ck(!request('status')['can_complete'],'Overlap denies '.$variant);
        reconciliationRecover(false);
        ck(JPIODFW_ProductsModel::$offsets===[]&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[]&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===0,'No I/O on overlap '.$variant);
        ck($GLOBALS['checkpoint']===$base,'Unchanged on overlap '.$variant);
    }
    function reconciliationArchiveMissing(): void {
        $base=reconciliationBase();resetCompletionGlobals($base);reconciliationArchiveFill();
        unset(\Bakata\Core\Intelligence\VisibleCatalogPanel::$archive['98208']);
        defineReconciliationGrant($base);
        ck(request('status')['can_complete'],'Eligible before assembly');
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===0,'Predicate does no archive I/O');
        reconciliationRecover(false);
        $a=$GLOBALS['checkpoint']['deferred_attempt'];
        ck($a['phase']==='provider-unconfirmed'&&$a['code']===null&&$a['second']===null,'Attempt consumed, no durable half');
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===2,'Assembly stops at first missing row');
        ck(JPIODFW_ProductsModel::$offsets===[]&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[]&&$GLOBALS['checkpoint']['pages']===606,'No provider, archive or progress');
        reconciliationRecover(false);
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===2,'Same grant never reassembles');
    }
    function reconciliationArchiveCorrupt(): void {
        $base=reconciliationBase();resetCompletionGlobals($base);reconciliationArchiveFill();
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveCorrupt=['98225'];
        defineReconciliationGrant($base);
        reconciliationRecover(false);
        $a=$GLOBALS['checkpoint']['deferred_attempt'];
        ck($a['phase']==='provider-unconfirmed'&&$a['second']===null,'Corrupt digest leaves no durable half');
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===3,'Assembly stops at corrupt row');
        ck(JPIODFW_ProductsModel::$offsets===[]&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[]&&$GLOBALS['checkpoint']['pages']===606,'No persist on corrupt archive');
    }
    function reconciliationArchiveTampered(): void {
        $base=reconciliationBase();resetCompletionGlobals($base);reconciliationArchiveFill();
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$archive['98253']['store']='wrong';
        defineReconciliationGrant($base);
        reconciliationRecover(false);
        $a=$GLOBALS['checkpoint']['deferred_attempt'];
        ck($a['phase']==='provider-unconfirmed'&&$a['second']===null,'Tampered row never durable');
        ck(JPIODFW_ProductsModel::$offsets===[]&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[]&&$GLOBALS['checkpoint']['pages']===606,'No persist on tampered row');
    }
    function reconciliationRestartNewGrant(): void {
        $s=reconciliationBase();
        $s['deferred_attempt']=['grant'=>str_repeat('d',64),'deferred_sha256'=>hash('sha256',serialize($s['deferred_split'])),
            'phase'=>'provider-unconfirmed','started_at'=>time()-60,'code'=>null,'second'=>null];
        resetCompletionGlobals($s);reconciliationArchiveFill();defineReconciliationGrant($s);
        $res=reconciliationRecover(true);
        ck($res['pages']===607&&JPIODFW_ProductsModel::$offsets===[], 'New grant restarts without provider read');
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===5,'Reassembled once');
    }
    function reconciliationPrebuiltAttempt(string $phase): array {
        $base=reconciliationBase();
        $g=array_merge(['page'=>607,'expires_at'=>time()+600,'checkpoint_sha256'=>hash('sha256',serialize($base)),'transport_verified'=>true,'candidate_ids'=>reconciliationIds()],[]);
        $digest=hash('sha256',serialize($g));
        $half=completionHalf(array_slice(reconciliationIds(),5),time()-600);$half['grant']=$digest;
        $attempt=['grant'=>$digest,'deferred_sha256'=>hash('sha256',serialize($base['deferred_split'])),
            'phase'=>$phase,'started_at'=>time()-60,'code'=>null,'second'=>$half];
        $s=$base;$s['deferred_attempt']=$attempt;
        return [$s,$g];
    }
    function reconciliationResumePrebuilt(): void {
        [$s,$g]=reconciliationPrebuiltAttempt('projection-unconfirmed');
        resetCompletionGlobals($s);
        define('BAKATA_DROPI_CATALOG_DEFERRED_RECONCILIATION',$g);
        ck(request('status')['can_complete'],'Durable half resumable');
        $res=reconciliationRecover(true);
        ck($res['pages']===607&&JPIODFW_ProductsModel::$offsets===[], 'Closed without provider read');
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===0,'Resume reassembles nothing');
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes[0]===reconciliationIds(),'Canonical batch on resume');
    }
    function reconciliationResumeScenario(string $variant): void {
        $base=reconciliationBase();resetCompletionGlobals($base);reconciliationArchiveFill();defineReconciliationGrant($base);
        $GLOBALS['fail_save_at']=['projection'=>3,'archive'=>4,'checkpoint'=>5][$variant];
        reconciliationRecover(false);
        $phase=['projection'=>'projection-unconfirmed','archive'=>'archive-unconfirmed','checkpoint'=>'checkpoint-unconfirmed'][$variant];
        ck($GLOBALS['checkpoint']['deferred_attempt']['phase']===$phase,'Crash phase '.$variant);
        ck(JPIODFW_ProductsModel::$offsets===[], 'Crash without provider read '.$variant);
        $expected=[];
        foreach([$GLOBALS['checkpoint']['deferred_split']['stage']['captured_at'],$GLOBALS['checkpoint']['deferred_attempt']['second']['captured_at']] as $at)$expected[]=gmdate('Y-m-d\TH:i:s',$at).'.000Z';
        $GLOBALS['checkpoint']['at']=0;
        $lookups=\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups;
        $rows=count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$rows);
        $observed=count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$observed);
        $res=reconciliationRecover(true);
        ck(JPIODFW_ProductsModel::$offsets===[], 'Resume without provider read '.$variant);
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===$lookups,'Resume without reassembly '.$variant);
        ck($res['pages']===607,'Closed on resume '.$variant);
        foreach(array_slice(\Bakata\Core\Intelligence\VisibleCatalogPanel::$observed,$observed) as $at)ck(in_array($at,$expected,true),'Stored capture time only');
        $result=end(\Bakata\Core\Intelligence\VisibleCatalogPanel::$results);
        if($variant==='projection')ck($result===['inserted'=>10,'replayed'=>0],'First archive on resume');
        else {ck($result===['inserted'=>0,'replayed'=>10],'Pure replay '.$variant);ck(count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$rows)===$rows,'No extra observations '.$variant);}
    }
    function reconciliationCrashEarly(string $variant): void {
        $base=reconciliationBase();resetCompletionGlobals($base);reconciliationArchiveFill();defineReconciliationGrant($base);
        $GLOBALS['fail_save_at']=$variant==='first-save'?1:2;
        reconciliationRecover(false);
        ck(JPIODFW_ProductsModel::$offsets===[], 'No provider read '.$variant);
        if($variant==='first-save')ck($GLOBALS['checkpoint']===$base&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===0,'First save not applied, nothing assembled');
        else {ck($GLOBALS['checkpoint']['deferred_attempt']['phase']==='provider-unconfirmed'&&$GLOBALS['checkpoint']['deferred_attempt']['second']===null,'Second half not durable');ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===5&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[],'Assembled once, never persisted');}
    }
    function reconciliationRoutingExclusive(): void {
        $base=reconciliationBase();resetCompletionGlobals($base);
        defineCompletionGrant($base);
        $bad=reconciliationIds();$bad[9]='98260';
        define('BAKATA_DROPI_CATALOG_DEFERRED_RECONCILIATION',['page'=>607,'expires_at'=>time()+600,'checkpoint_sha256'=>hash('sha256',serialize($base)),'transport_verified'=>true,'candidate_ids'=>$bad]);
        ck(request('status')['can_complete'],'Normal predicate alone advertises completion');
        reconciliationRecover(false);
        ck(JPIODFW_ProductsModel::$offsets===[]&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===0,'Defined reconciliation grant blocks positional fallback');
        ck($GLOBALS['checkpoint']===$base,'Unchanged under exclusive routing');
    }
    function reconciliationRetryNoninterference(): void {
        $base=reconciliationBase([608=>['phase'=>'provider-unconfirmed','code'=>'transport','at'=>1]]);$base['cursor']=609;
        resetCompletionGlobals($base);reconciliationArchiveFill();defineReconciliationGrant($base);
        $res=reconciliationRecover(true);
        ck($res['pages']===607&&JPIODFW_ProductsModel::$offsets===[], 'Closed 607 only');
        $c=$GLOBALS['checkpoint'];
        ck(array_keys($c['blocked'])===[608]&&!isset($c['blocked_attempt']),'Generic block untouched, no blocked attempt');
        request('retry-blocked',['expected_page'=>'607','confirm'=>'retry-blocked-607'],false);
        ck(JPIODFW_ProductsModel::$offsets===[], 'Deferred page still denied on generic path');
    }
    function reconciliationConfirmations(): void {
        $base=reconciliationBase();resetCompletionGlobals($base);reconciliationArchiveFill();defineReconciliationGrant($base);
        foreach([['expected_page'=>'608','confirm'=>'deferred-607'],['expected_page'=>'607','confirm'=>'wrong']] as $extra){
            reconciliationRecover(false,$extra);
            ck($GLOBALS['checkpoint']===$base&&JPIODFW_ProductsModel::$offsets===[]&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===0,'Confirmation rejects before I/O');
        }
        request('recover',['confirm'=>'deferred-607'],false);
        ck($GLOBALS['checkpoint']===$base&&JPIODFW_ProductsModel::$offsets===[]&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===0,'Missing page rejects before I/O');
    }
    function reconciliationStopBlocked(): void {
        $base=reconciliationBase([608=>['phase'=>'provider-unconfirmed','code'=>'http-429','at'=>1]]);$base['cursor']=609;
        resetCompletionGlobals($base);reconciliationArchiveFill();defineReconciliationGrant($base);
        ck(!request('status')['can_complete'],'Stop code denies reconciliation');
        reconciliationRecover(false);
        ck(JPIODFW_ProductsModel::$offsets===[]&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===0,'No I/O on stop code');
    }
    function reconciliationExpiredMidAttempt(): void {
        [$s,$g]=reconciliationPrebuiltAttempt('archive-unconfirmed');
        $g['expires_at']=time()-1;
        resetCompletionGlobals($s);
        define('BAKATA_DROPI_CATALOG_DEFERRED_RECONCILIATION',$g);
        ck(!request('status')['can_complete'],'Expired mid-attempt is terminal');
        reconciliationRecover(false);
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[]&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===0,'No archive on expired resume');
        ck($GLOBALS['checkpoint']['deferred_attempt']['second']['ids']===array_slice(reconciliationIds(),5),'Durable half preserved');
    }
    function reconciliationNoAdvanceWithoutTen(): void {
        $base=reconciliationBase();resetCompletionGlobals($base);reconciliationArchiveFill();defineReconciliationGrant($base);
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$forceCount=9;
        reconciliationRecover(false);
        ck($GLOBALS['checkpoint']['pages']===606&&($GLOBALS['checkpoint']['deferred_attempt']['phase']??null)==='archive-unconfirmed','Exact count gate');
        ck(JPIODFW_ProductsModel::$offsets===[], 'No provider read');
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$forceCount=-1;$GLOBALS['checkpoint']['at']=0;
        ck(reconciliationRecover(true)['pages']===607,'Closes when count is exact');
    }
    function reconciliationRejectNewGrant(string $phase): void {
        // A fresh valid grant bound to the current checkpoint must not resume or
        // substitute a durable second half: from projection onward only the
        // original grant that produced that half may resume it.
        [$s,$_g]=reconciliationPrebuiltAttempt($phase.'-unconfirmed');
        $second=$s['deferred_attempt']['second'];
        resetCompletionGlobals($s);reconciliationArchiveFill();defineReconciliationGrant($s);
        ck(!request('status')['can_complete'],'New grant cannot resume durable second half '.$phase);
        reconciliationRecover(false);
        ck(JPIODFW_ProductsModel::$offsets===[], 'No provider read on new-grant resume '.$phase);
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===0,'No reassembly on new-grant resume '.$phase);
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[], 'No archive write on new-grant resume '.$phase);
        ck($GLOBALS['checkpoint']===$s,'Checkpoint unchanged on new-grant resume '.$phase);
        ck($GLOBALS['checkpoint']['deferred_attempt']['second']===$second,'Durable second half preserved '.$phase);
    }
    function reconciliationStagedNonCanonical(): void {
        // Canonical grant, but the preserved staged half is not the canonical
        // first five: the predicate must deny before any archive/provider I/O.
        $base=reconciliationBase();
        $staged=['98016','98017','98018','98101','98106'];
        $rows=[];foreach($staged as $id)$rows[]=completionRow($id);
        $base['deferred_split']['stage']['ids']=$staged;
        $base['deferred_split']['stage']['rows']=$rows;
        resetCompletionGlobals($base);reconciliationArchiveFill();defineReconciliationGrant($base);
        ck(!request('status')['can_complete'],'Non-canonical staged half denies canonical grant');
        reconciliationRecover(false);
        ck(JPIODFW_ProductsModel::$offsets===[], 'No provider read on non-canonical staged half');
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$archiveLookups===0,'No archive I/O on non-canonical staged half');
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[], 'No archive write on non-canonical staged half');
        ck($GLOBALS['checkpoint']===$base,'Checkpoint unchanged on non-canonical staged half');
    }
    // ---- Blocked retry harness: each grant variant runs in its own process (constants are immutable).
    function blockedBase(): array {
        return ['version'=>2,'owner'=>1,'target_pages'=>1000,'pages'=>607,
            'ids'=>array_map('strval',range(1,6070)),'at'=>0,'covered'=>range(1,607),
            'blocked'=>[608=>['phase'=>'provider-unconfirmed','code'=>'transport','at'=>1]],
            'last_page'=>607,'state'=>'ready','range_start'=>609,'range_end'=>1000,'cursor'=>609,'paused'=>false];
    }
    function blockedDeferredBase(): array {
        $s=blockedBase();
        $s['pages']=606;$s['ids']=array_map('strval',range(1,6060));$s['covered']=range(1,606);$s['last_page']=606;
        $s['blocked']=[607=>['phase'=>'provider-unconfirmed','code'=>'transport','at'=>1],
            608=>['phase'=>'provider-unconfirmed','code'=>'transport','at'=>1]];
        $s['deferred_split']=['page'=>607,'prior_id'=>6060,'stage'=>completionHalf(range(6061,6065))];
        return $s;
    }
    function defineBlockedGrant(array $s,array $overrides=[]): array {
        $g=array_merge(['page'=>608,'expires_at'=>time()+600,'checkpoint_sha256'=>hash('sha256',serialize($s)),'transport_verified'=>true],$overrides);
        define('BAKATA_DROPI_CATALOG_BLOCKED_RETRY',$g);
        return $g;
    }
    function blockedRetry(bool $ok=true,array $extra=[],int $page=608): array {
        return request('retry-blocked',array_merge(['expected_page'=>(string)$page,'confirm'=>'retry-blocked-'.$page],$extra),$ok);
    }
    function blockedStage(string $grant,array $ids): array {
        $rows=[];foreach($ids as $id)$rows[]=completionRow((string)$id);
        return ['grant'=>$grant,'captured_at'=>time()-600,'ids'=>array_map('strval',$ids),'rows'=>$rows];
    }
    function blockedGrantScenario(string $variant): void {
        $base=blockedBase();resetCompletionGlobals($base);
        $g=['page'=>608,'expires_at'=>time()+600,'checkpoint_sha256'=>hash('sha256',serialize($base)),'transport_verified'=>true];
        $expect=false;$recover=false;$expectPage=608;
        switch($variant){
            case 'no_grant': $expectPage=null;break;
            case 'transport_false': $g['transport_verified']=false;break;
            case 'transport_int': $g['transport_verified']=1;break;
            case 'transport_string': $g['transport_verified']='true';break;
            case 'transport_null': $g['transport_verified']=null;break;
            case 'transport_missing': unset($g['transport_verified']);break;
            case 'not_array': $g='grant';$expectPage=null;break;
            case 'extra_key': $g['extra']=1;break;
            case 'page_string': $g['page']='608';$expectPage=null;break;
            case 'page_wrong': $g['page']=609;$expectPage=609;break;
            case 'expires_string': $g['expires_at']=(string)(time()+600);break;
            case 'expires_float': $g['expires_at']=(float)(time()+600);break;
            case 'expires_now': $g['expires_at']=time();break;
            case 'expires_max': $g['expires_at']=time()+86400;$expect=true;$recover=true;break;
            case 'expires_over': $g['expires_at']=time()+86401;break;
            case 'hash_upper': $g['checkpoint_sha256']=strtoupper(hash('sha256',serialize($base)));break;
            case 'hash_other': $g['checkpoint_sha256']=hash('sha256','other checkpoint');break;
            case 'expired': $g['expires_at']=time()-1;break;
            default: throw new \RuntimeException('Unknown blocked grant variant '.$variant);
        }
        if($variant!=='no_grant')define('BAKATA_DROPI_CATALOG_BLOCKED_RETRY',$g);
        $status=request('status');
        ck($status['can_retry_blocked']===$expect,'can_retry_blocked '.$variant);
        ck($status['retry_blocked_page']===$expectPage&&$status['retry_page']===$expectPage,'retry page '.$variant);
        ck($status['retry_phase']===null,'retry_phase '.$variant);
        $calls=count(JPIODFW_ProductsModel::$offsets);$writes=count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes);
        blockedRetry($recover);
        if($recover){
            ck(count(JPIODFW_ProductsModel::$offsets)===$calls+1,'One read '.$variant);
            ck($GLOBALS['checkpoint']['pages']===608&&!isset($GLOBALS['checkpoint']['blocked'][608],$GLOBALS['checkpoint']['blocked_attempt']),'Closed '.$variant);
        }else{
            ck(count(JPIODFW_ProductsModel::$offsets)===$calls&&count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes)===$writes,'No I/O '.$variant);
            ck($GLOBALS['checkpoint']===$base,'Unchanged '.$variant);
        }
    }
    function blockedHappy(): void {
        $base=blockedBase();resetCompletionGlobals($base);defineBlockedGrant($base);
        $status=request('status');
        ck($status['can_retry_blocked']&&$status['retry_blocked_page']===608&&$status['retry_phase']===null,'Retry status');
        ck($GLOBALS['checkpoint']===$base,'Status is pure');
        $res=blockedRetry(true);
        ck(JPIODFW_ProductsModel::$offsets===[6070]&&JPIODFW_ProductsModel::$sizes===[10],'Exact full-page read');
        ck(count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes)===1&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes[0]===array_map('strval',range(6071,6080)),'Single ten-row batch');
        $c=$GLOBALS['checkpoint'];
        ck($c['pages']===608&&$c['covered']===range(1,608)&&$c['blocked']===[]&&!isset($c['blocked_attempt']),'Atomic close');
        ck(count($c['ids'])===6080&&$res['unique']===6080&&!$res['can_retry_blocked'],'IDs merged, grant inert in status');
        ck($c['cursor']===609&&$c['range_start']===609&&$c['range_end']===1000&&$c['paused']===false,'Range untouched');
        $calls=count(JPIODFW_ProductsModel::$offsets);
        blockedRetry(false);
        ck(count(JPIODFW_ProductsModel::$offsets)===$calls,'Double attempt after close makes no read');
    }
    function blockedProviderFailure(): void {
        $base=blockedBase();resetCompletionGlobals($base);defineBlockedGrant($base);
        JPIODFW_ProductsModel::$failure='No se pudo consultar el catálogo.';
        blockedRetry(false);
        $a=$GLOBALS['checkpoint']['blocked_attempt'];
        ck($a['page']===608&&$a['phase']==='provider-unconfirmed'&&$a['code']==='transport'&&$a['stage']===null,'Durable provider code');
        ck($a['blocked_sha256']===hash('sha256',serialize($base['blocked'][608])),'Blocked digest stored');
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[]&&$GLOBALS['checkpoint']['pages']===607&&$GLOBALS['checkpoint']['blocked']===$base['blocked'],'No archive or progress');
        $calls=count(JPIODFW_ProductsModel::$offsets);
        blockedRetry(false);
        ck(count(JPIODFW_ProductsModel::$offsets)===$calls,'Same grant never retries');
        ck(!request('status')['can_retry_blocked'],'Consumed grant stays ineligible');
    }
    function blockedRestartAfterFailure(): void {
        $s=blockedBase();
        $s['blocked_attempt']=['grant'=>str_repeat('d',64),'page'=>608,'blocked_sha256'=>hash('sha256',serialize($s['blocked'][608])),
            'phase'=>'provider-unconfirmed','started_at'=>time()-60,'code'=>'transport','stage'=>null];
        resetCompletionGlobals($s);$g=defineBlockedGrant($s);
        $res=blockedRetry(true);
        ck(JPIODFW_ProductsModel::$offsets===[6070]&&$res['pages']===608&&!isset($GLOBALS['checkpoint']['blocked_attempt']),'New grant restarted and closed');
        ck(hash('sha256',serialize($g))!==str_repeat('d',64),'New grant differs');
    }
    function blockedRestartStaleGrantDenied(): void {
        $base=blockedBase();
        $s=$base;$s['blocked_attempt']=['grant'=>str_repeat('d',64),'page'=>608,'blocked_sha256'=>hash('sha256',serialize($base['blocked'][608])),
            'phase'=>'provider-unconfirmed','started_at'=>time()-60,'code'=>'transport','stage'=>null];
        resetCompletionGlobals($s);defineBlockedGrant($base);
        ck(!request('status')['can_retry_blocked'],'Stale pre-attempt grant denied on restart');
        $calls=count(JPIODFW_ProductsModel::$offsets);
        blockedRetry(false);
        ck(count(JPIODFW_ProductsModel::$offsets)===$calls&&$GLOBALS['checkpoint']===$s,'Stale grant makes no read, checkpoint unchanged');
    }
    function blockedSameGrantProviderNull(): void {
        $base=blockedBase();
        $g=defineBlockedGrant($base);
        $s=$base;$s['blocked_attempt']=['grant'=>hash('sha256',serialize($g)),'page'=>608,'blocked_sha256'=>hash('sha256',serialize($base['blocked'][608])),
            'phase'=>'provider-unconfirmed','started_at'=>time()-60,'code'=>null,'stage'=>null];
        resetCompletionGlobals($s);
        ck(!request('status')['can_retry_blocked'],'Same grant not eligible');
        $calls=count(JPIODFW_ProductsModel::$offsets);
        blockedRetry(false);
        ck(count(JPIODFW_ProductsModel::$offsets)===$calls&&$GLOBALS['checkpoint']===$s,'No read, unchanged');
    }
    function blockedStopCodes(): void {
        $base=blockedBase();
        $base['blocked'][609]=['phase'=>'provider-unconfirmed','code'=>'http-429','at'=>1];
        $base['range_start']=610;$base['cursor']=610;
        resetCompletionGlobals($base);defineBlockedGrant($base);
        ck(!request('status')['can_retry_blocked'],'Blocked stop code denies');
        $calls=count(JPIODFW_ProductsModel::$offsets);
        blockedRetry(false);
        ck(count(JPIODFW_ProductsModel::$offsets)===$calls,'No read on stop code');
    }
    function blockedStopAttempt(): void {
        $s=blockedBase();
        $s['blocked_attempt']=['grant'=>str_repeat('d',64),'page'=>608,'blocked_sha256'=>hash('sha256',serialize($s['blocked'][608])),
            'phase'=>'provider-unconfirmed','started_at'=>time()-60,'code'=>'http-429','stage'=>null];
        resetCompletionGlobals($s);defineBlockedGrant($s);
        ck(!request('status')['can_retry_blocked'],'Prior stop code denies restart');
        blockedRetry(false);
        ck(JPIODFW_ProductsModel::$offsets===[],'No read after prior stop');
    }
    function blockedNontransportBlocked(string $code): void {
        $s=blockedBase();$s['blocked'][608]['code']=$code;
        resetCompletionGlobals($s);defineBlockedGrant($s);
        ck(!request('status')['can_retry_blocked'],'Non-transport blocked code denies '.$code);
        blockedRetry(false);
        ck(JPIODFW_ProductsModel::$offsets===[]&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[]&&$GLOBALS['checkpoint']===$s,'No read on non-transport blocked '.$code);
    }
    function blockedOtherPageAttemptDenied(): void {
        $s=blockedBase();$s['blocked'][679]=['phase'=>'provider-unconfirmed','code'=>'transport','at'=>1];
        $s['blocked_attempt']=['grant'=>str_repeat('d',64),'page'=>608,'blocked_sha256'=>hash('sha256',serialize($s['blocked'][608])),
            'phase'=>'provider-unconfirmed','started_at'=>time()-60,'code'=>'transport','stage'=>null];
        resetCompletionGlobals($s);defineBlockedGrant($s,['page'=>679]);
        $status=request('status');
        ck(!$status['can_retry_blocked']&&$status['retry_blocked_page']===608&&$status['retry_phase']==='provider-unconfirmed','Attempt for 608 serializes grant for 679');
        blockedRetry(false,[],679);
        ck(JPIODFW_ProductsModel::$offsets===[]&&$GLOBALS['checkpoint']===$s,'Other-page grant makes no read');
        blockedRetry(false,[],608);
        ck(JPIODFW_ProductsModel::$offsets===[]&&$GLOBALS['checkpoint']===$s,'Attempt page with other-page grant makes no read');
    }
    function blockedCoveredPageDenied(): void {
        $s=blockedBase();
        $s['covered']=range(1,608);$s['pages']=608;$s['ids']=array_map('strval',range(1,6080));$s['last_page']=608;
        resetCompletionGlobals($s);defineBlockedGrant($s);
        ck(!request('status')['can_retry_blocked'],'Covered page denied despite blocked entry and grant');
        blockedRetry(false);
        ck(JPIODFW_ProductsModel::$offsets===[]&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[]&&$GLOBALS['checkpoint']===$s,'Covered page makes no read or write');
    }
    function blockedDeferredNonInterference(): void {
        $s=blockedDeferredBase();$deferred=$s['deferred_split'];
        resetCompletionGlobals($s);defineBlockedGrant($s);
        $res=blockedRetry(true);
        ck(JPIODFW_ProductsModel::$offsets===[6070]&&JPIODFW_ProductsModel::$sizes===[10],'Generic read beside deferred');
        $c=$GLOBALS['checkpoint'];
        ck($c['deferred_split']===$deferred&&isset($c['blocked'][607])&&!isset($c['blocked'][608],$c['blocked_attempt'], $c['deferred_attempt']),'Deferred untouched, generic closed');
        ck($c['pages']===607&&$c['covered']===array_merge(range(1,606),[608])&&$c['cursor']===609&&$res['staged_count']===5,'Coverage and staged half intact');
    }
    function blockedDeferredPageDenied(): void {
        $s=blockedDeferredBase();resetCompletionGlobals($s);
        defineBlockedGrant($s,['page'=>607]);
        ck(!request('status')['can_retry_blocked'],'Deferred page denied by generic path');
        blockedRetry(false,[],607);
        ck(JPIODFW_ProductsModel::$offsets===[]&&$GLOBALS['checkpoint']===$s,'No read, deferred unchanged');
    }
    function blockedCrashScenario(string $variant): void {
        $base=blockedBase();resetCompletionGlobals($base);defineBlockedGrant($base);
        if($variant==='persist') \Bakata\Core\Intelligence\VisibleCatalogPanel::$fail=true;
        else $GLOBALS['fail_save_at']=['first-save'=>1,'second-save'=>2,'advance-archive'=>3,'advance-checkpoint'=>4,'close'=>5][$variant];
        blockedRetry(false);
        $a=$GLOBALS['checkpoint']['blocked_attempt']??null;
        $writes=count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes);
        ck(isset($GLOBALS['checkpoint']['blocked'][608])||$variant==='first-save','Page stays blocked during attempt');
        if($variant==='first-save')ck($a===null&&JPIODFW_ProductsModel::$offsets===[]&&$writes===0,'First save not applied');
        elseif($variant==='second-save')ck($a['phase']==='provider-unconfirmed'&&$a['code']===null&&$a['stage']===null&&count(JPIODFW_ProductsModel::$offsets)===1&&$writes===0,'Stage not durable');
        elseif($variant==='advance-archive')ck($a['phase']==='projection-unconfirmed'&&$a['stage']!==null&&count(JPIODFW_ProductsModel::$offsets)===1&&$writes===0,'Stage durable before archive');
        elseif($variant==='persist')ck($a['phase']==='archive-unconfirmed'&&$writes===0,'Persist failed in archive phase');
        elseif($variant==='advance-checkpoint')ck($a['phase']==='archive-unconfirmed'&&$writes===1,'Archive written, advance failed');
        elseif($variant==='close')ck($a['phase']==='checkpoint-unconfirmed'&&$writes===1&&$GLOBALS['checkpoint']['pages']===607,'Close not applied');
    }
    function blockedResumeScenario(string $variant): void {
        $base=blockedBase();resetCompletionGlobals($base);defineBlockedGrant($base);
        $GLOBALS['fail_save_at']=['projection'=>3,'archive'=>4,'checkpoint'=>5][$variant];
        blockedRetry(false);
        $phase=['projection'=>'projection-unconfirmed','archive'=>'archive-unconfirmed','checkpoint'=>'checkpoint-unconfirmed'][$variant];
        ck($GLOBALS['checkpoint']['blocked_attempt']['phase']===$phase,'Crash phase '.$variant);
        // Projection only: rows are not archived yet, so backdating the stored time cannot
        // break a legitimate replay. A resume using time() instead differs by 600 seconds.
        if($variant==='projection')$GLOBALS['checkpoint']['blocked_attempt']['stage']['captured_at']=time()-600;
        $expected=gmdate('Y-m-d\TH:i:s',$GLOBALS['checkpoint']['blocked_attempt']['stage']['captured_at']).'.000Z';
        $GLOBALS['checkpoint']['at']=0;
        $calls=count(JPIODFW_ProductsModel::$offsets);$rows=count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$rows);
        $observed=count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$observed);$decodes=count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$decodes);
        $res=blockedRetry(true);
        ck(count(JPIODFW_ProductsModel::$offsets)===$calls,'Resume without read '.$variant);
        ck($res['pages']===608&&!isset($GLOBALS['checkpoint']['blocked'][608],$GLOBALS['checkpoint']['blocked_attempt']),'Closed on resume '.$variant);
        foreach(array_slice(\Bakata\Core\Intelligence\VisibleCatalogPanel::$observed,$observed) as $at)ck($at===$expected,'Stored capture time only');
        ck(array_slice(\Bakata\Core\Intelligence\VisibleCatalogPanel::$decodes,$decodes)===[$expected],'Stored capture decoded on resume '.$variant);
        $result=end(\Bakata\Core\Intelligence\VisibleCatalogPanel::$results);
        if($variant==='projection')ck($result===['inserted'=>10,'replayed'=>0],'First archive on resume');
        else {ck($result===['inserted'=>0,'replayed'=>10],'Pure replay '.$variant);ck(count(\Bakata\Core\Intelligence\VisibleCatalogPanel::$rows)===$rows,'No extra observations '.$variant);}
    }
    function blockedRejectNewGrant(string $phase): void {
        $s=blockedBase();
        $stage=blockedStage(str_repeat('e',64),range(6071,6080));
        $s['blocked_attempt']=['grant'=>str_repeat('e',64),'page'=>608,'blocked_sha256'=>hash('sha256',serialize($s['blocked'][608])),
            'phase'=>$phase,'started_at'=>time()-60,'code'=>null,'stage'=>$stage];
        resetCompletionGlobals($s);defineBlockedGrant($s);
        ck(!request('status')['can_retry_blocked'],'New grant rejected '.$phase);
        blockedRetry(false);
        ck(JPIODFW_ProductsModel::$offsets===[]&&$GLOBALS['checkpoint']['blocked_attempt']['stage']===$stage,'No read, stage untouched '.$phase);
    }
    function blockedBadPage(string $variant): void {
        $base=blockedBase();resetCompletionGlobals($base);defineBlockedGrant($base);
        if($variant==='short')JPIODFW_ProductsModel::$modeCount=9;
        elseif($variant==='zero')JPIODFW_ProductsModel::$modeEmptySuccess=true;
        elseif($variant==='duplicate')JPIODFW_ProductsModel::$modeIds=array_merge(['6071','6071'],array_map('strval',range(6072,6079)));
        elseif($variant==='unordered')JPIODFW_ProductsModel::$modeIds=array_map('strval',array_reverse(range(6071,6080)));
        elseif($variant==='undecodable')JPIODFW_ProductsModel::$bad_projection=true;
        blockedRetry(false);
        $a=$GLOBALS['checkpoint']['blocked_attempt'];
        ck($a['phase']==='provider-unconfirmed'&&$a['code']===null&&$a['stage']===null,'No durable stage '.$variant);
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[]&&$GLOBALS['checkpoint']['pages']===607&&isset($GLOBALS['checkpoint']['blocked'][608]),'No archive or progress '.$variant);
    }
    function blockedNoAdvanceWithoutTen(): void {
        $base=blockedBase();resetCompletionGlobals($base);defineBlockedGrant($base);
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$forceCount=9;
        blockedRetry(false);
        ck($GLOBALS['checkpoint']['pages']===607&&($GLOBALS['checkpoint']['blocked_attempt']['phase']??null)==='archive-unconfirmed','Exact count gate');
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$forceCount=-1;$GLOBALS['checkpoint']['at']=0;
        ck(blockedRetry(true)['pages']===608,'Closes when count is exact');
    }
    function blockedPersistConflict(): void {
        $base=blockedBase();resetCompletionGlobals($base);defineBlockedGrant($base);
        $GLOBALS['fail_save_at']=3;blockedRetry(false);
        ck(($GLOBALS['checkpoint']['blocked_attempt']['phase']??null)==='projection-unconfirmed'&&$GLOBALS['checkpoint']['blocked_attempt']['stage']!==null,'Stage durable before conflict');
        $stage=$GLOBALS['checkpoint']['blocked_attempt']['stage'];
        $identity=hash('sha256',json_encode([$stage['rows'][0]['store'],(string)$stage['rows'][0]['external_id']],JSON_THROW_ON_ERROR));
        $at=gmdate('Y-m-d\TH:i:s',$stage['captured_at']).'.000Z';
        \Bakata\Core\Intelligence\VisibleCatalogPanel::$rows[$identity.'|'.$at]=str_repeat('f',64);
        $GLOBALS['checkpoint']['at']=0;
        blockedRetry(false);
        ck(($GLOBALS['checkpoint']['blocked_attempt']['phase']??null)==='archive-unconfirmed','Conflict stays in archive phase');
        ck($GLOBALS['checkpoint']['pages']===607&&isset($GLOBALS['checkpoint']['blocked'][608]),'Conflict does not advance');
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[]&&array_keys(\Bakata\Core\Intelligence\VisibleCatalogPanel::$rows)===[$identity.'|'.$at],'No inserted prefix after conflict');
        ck(request('status')['retry_phase']==='archive-unconfirmed','Checkpoint remains valid after conflict');
        $GLOBALS['checkpoint']['at']=0;
        blockedRetry(false);
        ck($GLOBALS['checkpoint']['pages']===607,'Repeated conflict does not close');
    }
    function blockedConfirmations(): void {
        $base=blockedBase();resetCompletionGlobals($base);defineBlockedGrant($base);
        foreach([['expected_page'=>'609','confirm'=>'retry-blocked-608'],['expected_page'=>'608','confirm'=>'wrong']] as $extra){
            blockedRetry(false,$extra);
            ck($GLOBALS['checkpoint']===$base&&JPIODFW_ProductsModel::$offsets===[],'Confirmation rejects before I/O');
        }
        request('retry-blocked',['confirm'=>'retry-blocked-608'],false);
        ck($GLOBALS['checkpoint']===$base&&JPIODFW_ProductsModel::$offsets===[],'Missing page rejects before I/O');
    }
    function blockedExpiredMidAttempt(): void {
        $s=blockedBase();
        $s['blocked_attempt']=['grant'=>str_repeat('e',64),'page'=>608,'blocked_sha256'=>hash('sha256',serialize($s['blocked'][608])),
            'phase'=>'archive-unconfirmed','started_at'=>time()-60,'code'=>null,'stage'=>blockedStage(str_repeat('e',64),range(6071,6080))];
        resetCompletionGlobals($s);defineBlockedGrant($s,['expires_at'=>time()-1]);
        ck(!request('status')['can_retry_blocked'],'Expired mid-attempt is terminal');
        blockedRetry(false);
        ck($GLOBALS['checkpoint']['blocked_attempt']['stage']!==null&&\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[], 'No archive on expired resume');
        ck(JPIODFW_ProductsModel::$offsets===[],'No read on expired resume');
    }
    function blockedLocks(): void {
        $base=blockedBase();resetCompletionGlobals($base);defineBlockedGrant($base);
        Database::$lockAvailable=false;
        blockedRetry(false);
        ck($GLOBALS['checkpoint']===$base&&JPIODFW_ProductsModel::$offsets===[],'Busy lock creates nothing');
        $s=$base;$s['blocked_attempt']=['grant'=>hash('sha256',serialize(BAKATA_DROPI_CATALOG_BLOCKED_RETRY)),'page'=>608,
            'blocked_sha256'=>hash('sha256',serialize($base['blocked'][608])),'phase'=>'projection-unconfirmed','started_at'=>time()-60,'code'=>null,
            'stage'=>blockedStage(hash('sha256',serialize(BAKATA_DROPI_CATALOG_BLOCKED_RETRY)),range(6071,6080))];
        resetCompletionGlobals($s);
        Database::$loseLockAt=1;$GLOBALS['checkpoint']['at']=0;
        blockedRetry(false);
        ck(\Bakata\Core\Intelligence\VisibleCatalogPanel::$writes===[]&&$GLOBALS['checkpoint']['blocked_attempt']['phase']==='projection-unconfirmed','Lost lock stops before archive');
    }
    function blockedValidationMatrix(): void {
        $base=blockedBase();
        $s=$base;$s['blocked_attempt']=['grant'=>str_repeat('e',64),'page'=>608,'blocked_sha256'=>hash('sha256',serialize($base['blocked'][608])),
            'phase'=>'projection-unconfirmed','started_at'=>time()-60,'code'=>null,'stage'=>blockedStage(str_repeat('e',64),range(6071,6080))];
        resetCompletionGlobals($s);request('status');
        $mutations=[
            'projection_without_stage'=>static function(array &$x): void {$x['blocked_attempt']['stage']=null;},
            'provider_with_stage'=>static function(array &$x): void {$x['blocked_attempt']['phase']='provider-unconfirmed';},
            'code_outside_provider'=>static function(array &$x): void {$x['blocked_attempt']['code']='transport';},
            'stage_grant_mismatch'=>static function(array &$x): void {$x['blocked_attempt']['stage']['grant']=str_repeat('f',64);},
            'stage_short'=>static function(array &$x): void {$x['blocked_attempt']['stage']['ids']=array_slice($x['blocked_attempt']['stage']['ids'],0,9);$x['blocked_attempt']['stage']['rows']=array_slice($x['blocked_attempt']['stage']['rows'],0,9);},
            'stage_order'=>static function(array &$x): void {$x['blocked_attempt']['stage']['ids'][1]=$x['blocked_attempt']['stage']['ids'][0];},
            'started_future'=>static function(array &$x): void {$x['blocked_attempt']['started_at']=time()+3600;},
            'blocked_digest_mismatch'=>static function(array &$x): void {$x['blocked_attempt']['blocked_sha256']=str_repeat('f',64);},
            'page_not_blocked'=>static function(array &$x): void {$x['blocked_attempt']['page']=609;},
            'page_covered'=>static function(array &$x): void {$x['blocked_attempt']['page']=607;},
        ];
        foreach($mutations as $mutate){$x=$s;$mutate($x);resetCompletionGlobals($x);request('status',[],false);}
    }
    function blockedValidationDeferredPage(): void {
        $s=blockedDeferredBase();
        $stage=blockedStage(str_repeat('e',64),range(6061,6070));
        $s['blocked_attempt']=['grant'=>str_repeat('e',64),'page'=>607,'blocked_sha256'=>hash('sha256',serialize($s['blocked'][607])),
            'phase'=>'projection-unconfirmed','started_at'=>time()-60,'code'=>null,'stage'=>$stage];
        resetCompletionGlobals($s);request('status',[],false);
        ck(JPIODFW_ProductsModel::$offsets===[],'Deferred attempt page rejected without read');
    }
    function blockedValidationCoveredPage(): void {
        $s=blockedBase();
        $s['covered']=range(1,608);$s['pages']=608;$s['ids']=array_map('strval',range(1,6080));$s['last_page']=608;
        $stage=blockedStage(str_repeat('e',64),range(6071,6080));
        $s['blocked_attempt']=['grant'=>str_repeat('e',64),'page'=>608,'blocked_sha256'=>hash('sha256',serialize($s['blocked'][608])),
            'phase'=>'projection-unconfirmed','started_at'=>time()-60,'code'=>null,'stage'=>$stage];
        resetCompletionGlobals($s);request('status',[],false);
        ck(JPIODFW_ProductsModel::$offsets===[],'Covered blocked attempt page rejected without read');
    }
    function blockedSequentialBase(array $closed): array {
        $remaining=array_values(array_diff([608,679,700],$closed));
        $covered=array_values(array_diff(range(1,1000),$remaining));
        $ids=[];
        foreach($covered as $p)foreach(range(($p-1)*10+1,$p*10)as $id)$ids[]=(string)$id;
        $blocked=[];
        foreach($remaining as $p)$blocked[$p]=['phase'=>'provider-unconfirmed','code'=>'transport','at'=>1];
        return ['version'=>2,'owner'=>1,'target_pages'=>1000,'pages'=>count($covered),'ids'=>$ids,'at'=>0,'covered'=>$covered,
            'blocked'=>$blocked,'last_page'=>1000,'state'=>'done','range_start'=>1,'range_end'=>1000,'cursor'=>1001,'paused'=>false];
    }
    function blockedSequentialStep(int $page): void {
        $closed=array_values(array_filter([608,679,700],static fn($p)=>$p<$page));
        $s=blockedSequentialBase($closed);
        resetCompletionGlobals($s);defineBlockedGrant($s,['page'=>$page]);
        $status=request('status');
        ck($status['can_retry_blocked']&&$status['retry_blocked_page']===$page,'Sequential status '.$page);
        $res=blockedRetry(true,[],$page);
        ck(JPIODFW_ProductsModel::$offsets===[($page-1)*10]&&JPIODFW_ProductsModel::$sizes===[10],'Sequential read '.$page);
        $c=$GLOBALS['checkpoint'];
        $remaining=array_values(array_diff([608,679,700],array_merge($closed,[$page])));
        ck(!isset($c['blocked'][$page],$c['blocked_attempt'])&&array_keys($c['blocked'])===$remaining,'Sequential close '.$page);
        ck($c['pages']===count($c['covered'])&&$c['pages']===1000-count($remaining),'Sequential pages '.$page);
        if($page===700){
            ck($c['covered']===range(1,1000)&&$c['blocked']===[]&&$c['pages']===1000&&count($c['ids'])===10000,'Missing zero at close');
            ck($res['blocked_pages']===[]&&$res['pages']===1000,'Missing zero status');
        }
    }
    function blockedCombinedBase(array $closed): array {
        $remaining=array_values(array_diff([608,679],$closed));
        $covered=array_values(array_diff(range(1,1000),array_merge([607],$remaining)));
        $ids=[];
        foreach($covered as $p)foreach(range(($p-1)*10+1,$p*10)as $id)$ids[]=(string)$id;
        $blocked=[607=>['phase'=>'provider-unconfirmed','code'=>'transport','at'=>1]];
        foreach($remaining as $p)$blocked[$p]=['phase'=>'provider-unconfirmed','code'=>'transport','at'=>1];
        return ['version'=>2,'owner'=>1,'target_pages'=>1000,'pages'=>count($covered),'ids'=>$ids,'at'=>0,'covered'=>$covered,
            'blocked'=>$blocked,'last_page'=>1000,'state'=>'done','range_start'=>1,'range_end'=>1000,'cursor'=>1001,'paused'=>false,
            'deferred_split'=>['page'=>607,'prior_id'=>6060,'stage'=>completionHalf(range(6061,6065))]];
    }
    function blockedCombinedStep(int $page): void {
        if($page===607){
            $s=blockedCombinedBase([608,679]);resetCompletionGlobals($s);defineCompletionGrant($s);
            $res=completionRecover(true);
            ck(JPIODFW_ProductsModel::$offsets===[6065]&&JPIODFW_ProductsModel::$sizes===[5],'Combined deferred second-half read');
            $c=$GLOBALS['checkpoint'];
            ck($c['covered']===range(1,1000)&&$c['blocked']===[]&&$c['pages']===1000&&count($c['ids'])===10000,'Combined missing zero');
            ck(!isset($c['deferred_split'],$c['deferred_attempt'])&&$res['pages']===1000,'Combined deferred closed');
            return;
        }
        $closed=$page===608?[]:[608];
        $s=blockedCombinedBase($closed);$deferred=$s['deferred_split'];
        resetCompletionGlobals($s);defineBlockedGrant($s,['page'=>$page]);
        $status=request('status');
        ck($status['can_retry_blocked']&&$status['retry_blocked_page']===$page,'Combined status '.$page);
        blockedRetry(true,[],$page);
        ck(JPIODFW_ProductsModel::$offsets===[($page-1)*10]&&JPIODFW_ProductsModel::$sizes===[10],'Combined generic read '.$page);
        $c=$GLOBALS['checkpoint'];
        $remaining=array_values(array_diff([608,679],array_merge($closed,[$page])));
        ck(!isset($c['blocked'][$page],$c['blocked_attempt'])&&array_keys($c['blocked'])===array_merge([607],$remaining),'Combined generic close '.$page);
        ck($c['deferred_split']===$deferred&&isset($c['blocked'][607]),'Combined deferred untouched '.$page);
        ck($c['pages']===count($c['covered'])&&$c['pages']===999-count($remaining),'Combined coverage count '.$page);
    }
    function blockedScenario(string $name): void {
        require_once __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/SessionCatalogPilot.php';
        if(!defined('BAKATA_DROPI_CATALOG_10000_AUTHORIZED'))define('BAKATA_DROPI_CATALOG_10000_AUTHORIZED',true);
        if(str_starts_with($name,'grant-')){blockedGrantScenario(substr($name,6));return;}
        if(str_starts_with($name,'crash-')){blockedCrashScenario(substr($name,6));return;}
        if(str_starts_with($name,'resume-')){blockedResumeScenario(substr($name,7));return;}
        if(str_starts_with($name,'reject-new-')){blockedRejectNewGrant(substr($name,11).'-unconfirmed');return;}
        if(str_starts_with($name,'bad-page-')){blockedBadPage(substr($name,9));return;}
        if(str_starts_with($name,'sequential-')){blockedSequentialStep((int)substr($name,11));return;}
        if(str_starts_with($name,'combined-')){blockedCombinedStep((int)substr($name,9));return;}
        if(str_starts_with($name,'nontransport-')){blockedNontransportBlocked(substr($name,13));return;}
        switch($name){
            case 'happy': blockedHappy();return;
            case 'provider-failure': blockedProviderFailure();return;
            case 'restart-after-failure': blockedRestartAfterFailure();return;
            case 'restart-stale-grant': blockedRestartStaleGrantDenied();return;
            case 'same-grant-provider-null': blockedSameGrantProviderNull();return;
            case 'stop-blocked': blockedStopCodes();return;
            case 'stop-attempt': blockedStopAttempt();return;
            case 'covered-page-denied': blockedCoveredPageDenied();return;
            case 'other-page-attempt-denied': blockedOtherPageAttemptDenied();return;
            case 'validation-deferred-page': blockedValidationDeferredPage();return;
            case 'validation-covered-page': blockedValidationCoveredPage();return;
            case 'persist-conflict': blockedPersistConflict();return;
            case 'no-advance': blockedNoAdvanceWithoutTen();return;
            case 'confirmations': blockedConfirmations();return;
            case 'expiry-mid-attempt': blockedExpiredMidAttempt();return;
            case 'locks': blockedLocks();return;
            case 'validation-matrix': blockedValidationMatrix();return;
            case 'deferred-noninterference': blockedDeferredNonInterference();return;
            case 'deferred-page-denied': blockedDeferredPageDenied();return;
        }
        throw new \RuntimeException('Unknown blocked scenario '.$name);
    }
    function runBlockedScenario(string $name): void {
        $process=proc_open([PHP_BINARY,__FILE__,'--blocked-scenario='.$name],[1=>['pipe','w'],2=>['pipe','w']],$pipes);
        if(!is_resource($process))throw new \RuntimeException('Cannot start '.$name);
        $out=stream_get_contents($pipes[1]);$err=stream_get_contents($pipes[2]);
        fclose($pipes[1]);fclose($pipes[2]);
        $exit=proc_close($process);
        ck($exit===0,'Blocked scenario '.$name.' failed: '.trim($err.' '.$out));
    }
    function reconciliationScenario(string $name): void {
        require_once __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/SessionCatalogPilot.php';
        if(!defined('BAKATA_DROPI_CATALOG_10000_AUTHORIZED'))define('BAKATA_DROPI_CATALOG_10000_AUTHORIZED',true);
        if(str_starts_with($name,'grant-')){reconciliationGrantScenario(substr($name,6));return;}
        if(str_starts_with($name,'overlap-')){reconciliationOverlapScenario(substr($name,8));return;}
        if(str_starts_with($name,'reject-new-')){reconciliationRejectNewGrant(substr($name,11));return;}
        if(str_starts_with($name,'crash-')){reconciliationCrashEarly(substr($name,6));return;}
        if($name==='resume-prebuilt'){reconciliationResumePrebuilt();return;}
        if(str_starts_with($name,'resume-')){reconciliationResumeScenario(substr($name,7));return;}
        switch($name){
            case 'happy': reconciliationHappy();return;
            case 'archive-missing': reconciliationArchiveMissing();return;
            case 'archive-corrupt': reconciliationArchiveCorrupt();return;
            case 'archive-tampered': reconciliationArchiveTampered();return;
            case 'restart-new-grant': reconciliationRestartNewGrant();return;
            case 'staged-noncanonical': reconciliationStagedNonCanonical();return;
            case 'resume-prebuilt': reconciliationResumePrebuilt();return;
            case 'routing-exclusive': reconciliationRoutingExclusive();return;
            case 'retry-noninterference': reconciliationRetryNoninterference();return;
            case 'confirmations': reconciliationConfirmations();return;
            case 'stop-blocked': reconciliationStopBlocked();return;
            case 'expiry-mid-attempt': reconciliationExpiredMidAttempt();return;
            case 'no-advance': reconciliationNoAdvanceWithoutTen();return;
        }
        throw new \RuntimeException('Unknown reconciliation scenario '.$name);
    }
    function runReconciliationScenario(string $name): void {
        $process=proc_open([PHP_BINARY,__FILE__,'--reconciliation-scenario='.$name],[1=>['pipe','w'],2=>['pipe','w']],$pipes);
        if(!is_resource($process))throw new \RuntimeException('Cannot start '.$name);
        $out=stream_get_contents($pipes[1]);$err=stream_get_contents($pipes[2]);
        fclose($pipes[1]);fclose($pipes[2]);
        $exit=proc_close($process);
        ck($exit===0,'Reconciliation scenario '.$name.' failed: '.trim($err.' '.$out));
    }
    function completionScenario(string $name): void {
        require_once __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/SessionCatalogPilot.php';
        if(!defined('BAKATA_DROPI_CATALOG_10000_AUTHORIZED'))define('BAKATA_DROPI_CATALOG_10000_AUTHORIZED',true);
        if(str_starts_with($name,'grant-')){completionGrantScenario(substr($name,6));return;}
        if(str_starts_with($name,'split-')){completionSplitScenario(substr($name,6));return;}
        if(str_starts_with($name,'reject-new-')){completionRejectNewGrant(substr($name,11).'-unconfirmed');return;}
        if(str_starts_with($name,'crash-')){completionCrashScenario(substr($name,6));return;}
        if(str_starts_with($name,'resume-')){completionResumeScenario(substr($name,7));return;}
        if(str_starts_with($name,'bad-half-')){completionBadSecondHalf(substr($name,9));return;}
        switch($name){
            case 'happy': completionHappy();return;
            case 'provider-failure': completionProviderFailure();return;
            case 'restart-after-failure': completionRestartAfterFailure();return;
            case 'same-grant-provider-null': completionSameGrantProviderNull();return;
            case 'stop-blocked': completionStopCodes();return;
            case 'stop-attempt': completionStopAttempt();return;
            case 'persist-conflict': completionPersistConflict();return;
            case 'persist-conflict-second': completionPersistConflictSecond();return;
            case 'no-advance': completionNoAdvanceWithoutTen();return;
            case 'semantic-tamper': completionSemanticTamper();return;
            case 'union-overlap': completionUnionOverlap();return;
            case 'later-range': completionLaterRange();return;
            case 'manual-reconciliation': completionManualReconciliation();return;
            case 'interleaving': completionInterleaving();return;
            case 'confirmations': completionConfirmations();return;
            case 'expiry-mid-attempt': completionExpiredMidAttempt();return;
            case 'locks': completionLocks();return;
            case 'validation-matrix': completionValidationMatrix();return;
        }
        throw new \RuntimeException('Unknown scenario '.$name);
    }
    function runCompletionScenario(string $name): void {
        $process=proc_open([PHP_BINARY,__FILE__,'--completion-scenario='.$name],[1=>['pipe','w'],2=>['pipe','w']],$pipes);
        if(!is_resource($process))throw new \RuntimeException('Cannot start '.$name);
        $out=stream_get_contents($pipes[1]);$err=stream_get_contents($pipes[2]);
        fclose($pipes[1]);fclose($pipes[2]);
        $exit=proc_close($process);
        ck($exit===0,'Scenario '.$name.' failed: '.trim($err.' '.$out));
    }
    $scenario=$argv[1]??null;
    if(is_string($scenario)&&str_starts_with($scenario,'--blocked-scenario=')){
        try{blockedScenario(substr($scenario,strlen('--blocked-scenario=')));echo "PASS\n";exit(0);}
        catch(\Throwable $e){fwrite(STDERR,$e->getMessage()."\n");exit(1);}
    }
    if(is_string($scenario)&&str_starts_with($scenario,'--completion-scenario=')){
        try{completionScenario(substr($scenario,strlen('--completion-scenario=')));echo "PASS\n";exit(0);}
        catch(\Throwable $e){fwrite(STDERR,$e->getMessage()."\n");exit(1);}
    }
    if(is_string($scenario)&&str_starts_with($scenario,'--reconciliation-scenario=')){
        try{reconciliationScenario(substr($scenario,strlen('--reconciliation-scenario=')));echo "PASS\n";exit(0);}
        catch(\Throwable $e){fwrite(STDERR,$e->getMessage()."\n");exit(1);}
    }
    $GLOBALS['checkpoint']=checkpoint(606,1000,'reserved');
    $before=$GLOBALS['checkpoint'];
    $s=request('status');ck($s['pages']===606&&$s['unique']===6060&&$s['state']==='reserved'&&$s['attempt_phase']==='legacy-unknown'&&!$s['can_start']&&!$s['can_resume'],'Legacy reserved checkpoint');
    ck($s['can_complete']===false&&$s['complete_page']===null&&$s['complete_phase']===null,'Legacy status carries the deferred completion contract');
    ck($s['can_retry_blocked']===false&&$s['retry_blocked_page']===null&&$s['retry_page']===null&&$s['retry_phase']===null,'Legacy status carries the blocked retry contract');
    request('start',['from_page'=>'607','to_page'=>'610'],false);request('resume',[],false);request('step',[],false);
    request('recover',['expected_page'=>'607','confirm'=>'repeat-once'],false);
    request('retry-blocked',['expected_page'=>'607','confirm'=>'retry-blocked-607'],false);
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
    $s=request('status');ck($s['blocked_pages']===[607,901]&&$s['editable_range']&&$s['pages']===608&&$s['can_retry_blocked']===false&&$s['retry_blocked_page']===null&&$s['retry_phase']===null,'Second gap retained');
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
    // Deferred completion (page 607): one subprocess per immutable-grant variant plus the state machine.
    $scenarios=[];
    foreach(['no_grant','transport_false','transport_int','transport_string','transport_null','transport_missing','not_array',
        'extra_key','page_string','page_wrong','expires_string','expires_float','expires_now','expires_max','expires_over',
        'hash_upper','expired'] as $variant)$scenarios[]='grant-'.$variant;
    foreach(['live','expired','mismatch'] as $variant)$scenarios[]='split-'.$variant;
    foreach(['projection','archive','checkpoint'] as $phase)$scenarios[]='reject-new-'.$phase;
    foreach(['first-save','second-save','advance-archive','persist','advance-checkpoint','close'] as $variant)$scenarios[]='crash-'.$variant;
    foreach(['projection','archive','checkpoint'] as $variant)$scenarios[]='resume-'.$variant;
    foreach(['short','six','zero','equal-last'] as $variant)$scenarios[]='bad-half-'.$variant;
    foreach(['stop-blocked','stop-attempt','same-grant-provider-null','restart-after-failure','happy','provider-failure',
        'persist-conflict','persist-conflict-second','no-advance','semantic-tamper','union-overlap','later-range','manual-reconciliation',
        'interleaving','confirmations','expiry-mid-attempt','locks','validation-matrix'] as $name)$scenarios[]=$name;
    foreach($scenarios as $name)runCompletionScenario($name);
    echo "Session catalog pilot deferred completion scenarios PASS (".count($scenarios)." scenarios)\n";
    // Generic blocked retry (608/679): one subprocess per immutable grant, sequential 608/679/700 to missing=0.
    $blockedScenarios=[];
    foreach(['no_grant','transport_false','transport_int','transport_string','transport_null','transport_missing','not_array',
        'extra_key','page_string','page_wrong','expires_string','expires_float','expires_now','expires_max','expires_over',
        'hash_upper','hash_other','expired'] as $variant)$blockedScenarios[]='grant-'.$variant;
    foreach(['projection','archive','checkpoint'] as $phase)$blockedScenarios[]='reject-new-'.$phase;
    foreach(['first-save','second-save','advance-archive','persist','advance-checkpoint','close'] as $variant)$blockedScenarios[]='crash-'.$variant;
    foreach(['projection','archive','checkpoint'] as $variant)$blockedScenarios[]='resume-'.$variant;
    foreach(['short','zero','duplicate','unordered','undecodable'] as $variant)$blockedScenarios[]='bad-page-'.$variant;
    foreach([608,679,700] as $page)$blockedScenarios[]='sequential-'.$page;
    foreach(['http-500','unclassified'] as $code)$blockedScenarios[]='nontransport-'.$code;
    foreach([608,679,607] as $page)$blockedScenarios[]='combined-'.$page;
    foreach(['happy','provider-failure','restart-after-failure','restart-stale-grant','same-grant-provider-null','stop-blocked','stop-attempt','no-advance',
        'confirmations','expiry-mid-attempt','locks','validation-matrix','deferred-noninterference','deferred-page-denied','covered-page-denied',
        'other-page-attempt-denied','validation-deferred-page','validation-covered-page','persist-conflict'] as $name)$blockedScenarios[]=$name;
    foreach($blockedScenarios as $name)runBlockedScenario($name);
    echo "Session catalog pilot blocked retry scenarios PASS (".count($blockedScenarios)." scenarios)\n";
    // Deferred reconciliation (607, no provider read): one subprocess per immutable grant.
    $reconciliationScenarios=[];
    foreach(['no_grant','transport_false','transport_int','transport_string','transport_null','transport_missing','not_array',
        'extra_key','page_string','page_float','page_wrong','expires_string','expires_float','expires_bool','expires_now','expires_max','expires_over',
        'hash_upper','hash_null','hash_int','hash_other','expired','candidate_missing','candidate_not_array','candidate_ints','candidate_altered_variant',
        'candidate_reordered','candidate_short','candidate_extra','candidate_duplicate','candidate_below'] as $variant)$reconciliationScenarios[]='grant-'.$variant;
    foreach(['projection','archive','checkpoint'] as $phase)$reconciliationScenarios[]='reject-new-'.$phase;
    foreach(['tail','after-gap'] as $variant)$reconciliationScenarios[]='overlap-'.$variant;
    foreach(['first-save','second-save'] as $variant)$reconciliationScenarios[]='crash-'.$variant;
    foreach(['projection','archive','checkpoint'] as $variant)$reconciliationScenarios[]='resume-'.$variant;
    foreach(['happy','archive-missing','archive-corrupt','archive-tampered','restart-new-grant','staged-noncanonical','resume-prebuilt',
        'routing-exclusive','retry-noninterference','confirmations','stop-blocked','expiry-mid-attempt','no-advance'] as $name)$reconciliationScenarios[]=$name;
    foreach($reconciliationScenarios as $name)runReconciliationScenario($name);
    echo "Session catalog pilot deferred reconciliation scenarios PASS (".count($reconciliationScenarios)." scenarios)\n";
    echo "Session catalog pilot range, diagnostic, manual, split and deferred recovery tests PASS\n";
}
