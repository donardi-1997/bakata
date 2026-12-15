<?php
/**
 * Bakatá Core release-managed catalog reader (from reviewed #659).
 * Authenticated operator-driven observations, no cron; no registration here.
 */
declare(strict_types=1);
defined('ABSPATH') || exit;

final class BakataReleaseSessionCatalogPilot {
    private const OPTION='bakata_session_catalog_pilot_v1';
    private const ACTION='bakata_session_catalog_pilot';
    private const STORE='2';
    private const PAGE_SIZE=10;
    private const INITIAL_PAGES=3;
    private const PAGES=10;
    private const EXTENDED_PAGES=100;
    private const FULL_PAGES=1000;
    private const COOLDOWN=10;
    // Last durable stage, not proof of the remote outcome. No exception text or provider payload.
    private const ATTEMPT_PHASES=['provider-unconfirmed','projection-unconfirmed','archive-unconfirmed','checkpoint-unconfirmed'];
    private const HALF=5;
    // Canonical 607 reconciliation identities: preserved staged half plus the five
    // smallest evidenced IDs in the (98105, 98276) gap. Exactly one list is admitted.
    private const RECONCILIATION_IDS=['98016','98017','98018','98101','98105','98167','98208','98225','98253','98259'];

    public static function allowed(): bool {
        return is_user_logged_in() && current_user_can('manage_options') && current_user_can('manage_woocommerce');
    }
    private static function text($v,int $max=512): string {
        if (!is_string($v) && !is_int($v)) return '';
        $s=trim(preg_replace('/\s+/u',' ',(string)$v)??'');
        if (strlen($s)>2048 || preg_match('/[\x00-\x1f\x7f]/u',$s)!==0 || preg_match('/\A.{0,'. $max .'}\z/usD',$s)!==1) return '';
        return $s;
    }
    private static function number($v): ?float {
        if (!is_int($v) && !is_float($v) && !(is_string($v)&&preg_match('/\A[0-9]{1,12}(?:\.[0-9]{1,4})?\z/D',$v))) return null;
        $n=(float)$v;
        return is_finite($n)&&$n>=0&&$n<=10000000000?$n:null;
    }
    private static function amount($v): string {
        $n=self::number($v);
        return $n===null?'':(string)(int)round($n);
    }
    private static function qty($v): ?int {
        $n=self::number($v);
        return $n!==null&&floor($n)===$n&&$n<=10000000?(int)$n:null;
    }
    private static function simpleStock(object $p): string {
        if (($p->type??null)!=='SIMPLE') return ''; // Do not equate variable stock with sellable quantity.
        $ws=$p->warehouse_product??null;
        if ($ws===null) { $q=self::qty($p->stock??null);return $q===null?'':(string)$q; }
        if (!is_array($ws)||!array_is_list($ws)||!$ws||count($ws)>1000) return '';
        $sum=0;$seen=[];
        foreach ($ws as $w) {
            if (!is_object($w)||($q=self::qty($w->stock??null))===null||$q>10000000-$sum) return '';
            if (isset($w->warehouse_id)) {
                $id=self::text($w->warehouse_id,30);
                if (!preg_match('/\A[1-9][0-9]{0,29}\z/D',$id)||isset($seen[$id])) return '';
                $seen[$id]=true;
            }
            $sum+=$q;
        }
        return (string)$sum;
    }
    private static function displayPrice(object $p): string {
        $base=self::number($p->sale_price??null);
        $plan=$p->user->plan??null;
        if ($base===null||!is_object($plan)) return '';
        $increment=self::number($plan->dropi_percent_product_supplier??null);
        $fixed=$plan->dropi_product_supplier_increment_fixed??null;
        if ($increment===null||!is_bool($fixed)) return '';
        return self::amount($base+($fixed?$increment:$base*$increment/100));
    }
    public static function project(array $items,?string $last): array {
        if (!array_is_list($items)||count($items)>self::PAGE_SIZE) throw new RuntimeException('Shape');
        $rows=[];$ids=[];
        foreach ($items as $p) {
            if (!is_object($p)||!is_object($p->store??null)||(string)($p->store->id??'')!==self::STORE) throw new RuntimeException('Store');
            $id=self::text($p->id??null,12);$title=self::text($p->name??null);$store=self::text($p->store->store??null);
            if (!preg_match('/\A[1-9][0-9]{0,11}\z/D',$id)||$title===''||$store!=='bakata.store'
                ||($last!==null&&(int)$id<=(int)$last)) throw new RuntimeException('Order');
            $cats=[];
            if (is_array($p->categories??null)) foreach (array_slice($p->categories,0,20) as $c) {
                if (is_object($c)&&($name=self::text($c->name??null,100))!=='') $cats[$name]=$name;
            }
            $rows[]=['external_id'=>$id,'sku'=>self::text($p->sku??null),'title'=>$title,
                'display_price'=>self::displayPrice($p),'suggested_price'=>self::amount($p->suggested_price??null),
                'display_stock'=>self::simpleStock($p),'category'=>self::text(implode(', ',array_values($cats))),
                'warehouse'=>self::text($p->user->name??null),'store'=>$store];
            $ids[]=$id;$last=$id;
        }
        return ['rows'=>$rows,'ids'=>$ids,'last'=>$last];
    }
    private static function saveState(array $s): void {
        if (!update_option(self::OPTION,$s,false) && get_option(self::OPTION,null)!==$s) throw new RuntimeException('Checkpoint');
        if (get_option(self::OPTION,null)!==$s) throw new RuntimeException('Checkpoint');
    }
    private static function state(): ?array {
        $s=get_option(self::OPTION,null);
        if ($s===null) return null;
        if (is_array($s)&&($s['version']??null)===2) return self::validateFlexible($s);
        if (!is_array($s)||($s['version']??null)!==1||!is_int($s['owner']??null)||$s['owner']!==get_current_user_id()
            ||!is_int($s['pages']??null)||$s['pages']<0||$s['pages']>self::FULL_PAGES
            ||!is_array($s['ids']??null)||!array_is_list($s['ids'])||count($s['ids'])>10000
            ||!is_int($s['at']??null)||!in_array($s['state']??null,['ready','reserved','done'],true)) throw new RuntimeException('Checkpoint invalid');
        $target=$s['target_pages']??self::INITIAL_PAGES;
        if (!in_array($target,[self::INITIAL_PAGES,self::PAGES,self::EXTENDED_PAGES,self::FULL_PAGES],true)||$s['pages']>$target||count($s['ids'])>$s['pages']*self::PAGE_SIZE) throw new RuntimeException('Checkpoint target');
        $prior=0;
        foreach ($s['ids'] as $id) {
            if (!is_string($id)||!preg_match('/\A[1-9][0-9]{0,11}\z/D',$id)||(int)$id<=$prior) throw new RuntimeException('Checkpoint order');
            $prior=(int)$id;
        }
        if ($s['state']!=='done'&&($s['pages']>=$target||count($s['ids'])!==$s['pages']*self::PAGE_SIZE)) throw new RuntimeException('Checkpoint count');
        if (array_key_exists('attempt_phase',$s)&&($s['state']!=='reserved'||!in_array($s['attempt_phase'],array_merge(self::ATTEMPT_PHASES,['split-first-confirmed']),true))) throw new RuntimeException('Checkpoint attempt phase');
        if (array_key_exists('split_stage',$s)) {
            $h=$s['split_stage'];
            if ($s['state']!=='reserved'||isset($s['range_end'])||!isset($s['attempt_phase'])) throw new RuntimeException('Split checkpoint');
            self::validateSplitStage($h,$s['ids']?(int)end($s['ids']):0);
        } elseif (($s['attempt_phase']??null)==='split-first-confirmed') throw new RuntimeException('Split stage missing');
        if (isset($s['provider_failure'])&&($s['state']!=='reserved'||($s['attempt_phase']??null)!=='provider-unconfirmed'
            ||!is_string($s['provider_failure'])||preg_match('/\\A(?:transport|integration|invalid-response|unclassified|http-[1-5][0-9]{2})\\z/D',$s['provider_failure'])!==1)) throw new RuntimeException('Provider diagnostic');
        $keys=['range_start','range_end','paused'];
        $present=count(array_filter($keys,static fn($key)=>array_key_exists($key,$s)));
        if ($present!==0) {
            if ($present!==3||!is_int($s['range_start'])||!is_int($s['range_end'])||!is_bool($s['paused'])
                ||$s['range_start']<1||$s['range_end']<$s['range_start']||$s['range_end']>$target
                ||$s['pages']<$s['range_start']-1||$s['pages']>$s['range_end']
                ||($s['state']==='reserved'&&$s['pages']>=$s['range_end'])
                ||($s['paused']&&($s['state']!=='ready'||$s['pages']>=$s['range_end']))) throw new RuntimeException('Checkpoint range');
        }
        return $s;
    }
    private static function validateSplitStage($h,int $prior): void {
        if (!is_array($h)||count($h)!==4
            ||!is_string($h['grant']??null)||preg_match('/\\A[a-f0-9]{64}\\z/D',$h['grant'])!==1
            ||!is_int($h['captured_at']??null)||$h['captured_at']<1||$h['captured_at']>time()
            ||!is_array($h['ids']??null)||!array_is_list($h['ids'])||count($h['ids'])!==self::HALF
            ||!is_array($h['rows']??null)||!array_is_list($h['rows'])||count($h['rows'])!==self::HALF) throw new RuntimeException('Split checkpoint');
        foreach ($h['ids'] as $i=>$id) {
            $row=$h['rows'][$i];
            if (!is_string($id)||preg_match('/\\A[1-9][0-9]{0,11}\\z/D',$id)!==1||(int)$id<=$prior
                ||!is_array($row)||($row['external_id']??null)!==$id||($row['store']??null)!=='bakata.store'
                ||array_keys($row)!==['external_id','sku','title','display_price','suggested_price','display_stock','category','warehouse','store']) throw new RuntimeException('Split identity');
            foreach ($row as $v) if (!is_string($v)||strlen($v)>2048) throw new RuntimeException('Split field');
            $prior=(int)$id;
        }
    }
    private static function validateRetryStage($h): void {
        if (!is_array($h)||count($h)!==4
            ||!is_string($h['grant']??null)||preg_match('/\A[a-f0-9]{64}\z/D',$h['grant'])!==1
            ||!is_int($h['captured_at']??null)||$h['captured_at']<1||$h['captured_at']>time()
            ||!is_array($h['ids']??null)||!array_is_list($h['ids'])||count($h['ids'])!==self::PAGE_SIZE
            ||!is_array($h['rows']??null)||!array_is_list($h['rows'])||count($h['rows'])!==self::PAGE_SIZE) throw new RuntimeException('Retry checkpoint');
        $prior=0;
        foreach ($h['ids'] as $i=>$id) {
            $row=$h['rows'][$i];
            if (!is_string($id)||preg_match('/\A[1-9][0-9]{0,11}\z/D',$id)!==1||(int)$id<=$prior
                ||!is_array($row)||($row['external_id']??null)!==$id||($row['store']??null)!=='bakata.store'
                ||array_keys($row)!==['external_id','sku','title','display_price','suggested_price','display_stock','category','warehouse','store']) throw new RuntimeException('Retry identity');
            foreach ($row as $v) if (!is_string($v)||strlen($v)>2048) throw new RuntimeException('Retry field');
            $prior=(int)$id;
        }
    }
    // Server-side deployment configuration only; never supplied by browser.
    // Set only after provider authorizes this scope and cadence.
    private static function extendedAuthorized(): bool {
        return defined('BAKATA_DROPI_CATALOG_1000_AUTHORIZED') && BAKATA_DROPI_CATALOG_1000_AUTHORIZED===true;
    }
    // Separate approval: the 1000-product trial must finish without provider issues.
    private static function fullAuthorized(): bool {
        return self::extendedAuthorized() && defined('BAKATA_DROPI_CATALOG_10000_AUTHORIZED')
            && BAKATA_DROPI_CATALOG_10000_AUTHORIZED===true;
    }
    private static function nextTarget(?array $s): ?int {
        if ($s===null||$s['state']!=='done') return null;
        $target=$s['target_pages']??self::INITIAL_PAGES;
        if ($s['pages']!==$target||count($s['ids'])!==$target*self::PAGE_SIZE) return null;
        if ($target===self::INITIAL_PAGES) return self::PAGES;
        if ($target===self::PAGES&&self::extendedAuthorized()) return self::EXTENDED_PAGES;
        if ($target===self::EXTENDED_PAGES&&self::fullAuthorized()) return self::FULL_PAGES;
        return null;
    }
    private static function authorizedTarget(int $target): bool {
        return in_array($target,[self::INITIAL_PAGES,self::PAGES],true)
            ||($target===self::EXTENDED_PAGES&&self::extendedAuthorized())
            ||($target===self::FULL_PAGES&&self::fullAuthorized());
    }
    private static function activeRange(?array $s): bool {
        return $s!==null&&$s['state']==='ready'&&isset($s['range_end'])&&$s['pages']<$s['range_end'];
    }
    private static function startTarget(?array $s): ?int {
        if ($s===null) return self::INITIAL_PAGES;
        if ($s['state']==='done') return self::nextTarget($s);
        $target=$s['target_pages']??self::INITIAL_PAGES;
        return $s['state']==='ready'&&!self::activeRange($s)&&self::authorizedTarget($target)?$target:null;
    }
    private static function rangePage($raw): int {
        if (!is_string($raw)||preg_match('/\A[1-9][0-9]{0,3}\z/D',$raw)!==1) throw new RuntimeException('Invalid range');
        $page=(int)$raw;
        if ($page>self::FULL_PAGES) throw new RuntimeException('Invalid range');
        return $page;
    }
    private static function assertRangeBinding(array $s): void {
        if (self::rangePage($_POST['from_page']??null)!==$s['range_start']
            ||self::rangePage($_POST['to_page']??null)!==$s['range_end']) throw new RuntimeException('Range changed');
    }
    private static function advanceAttempt(array $s,string $phase,string $lock): array {
        global $wpdb;
        $i=array_search($s['attempt_phase']??null,self::ATTEMPT_PHASES,true);
        if ($s['state']!=='reserved'||$i===false||(self::ATTEMPT_PHASES[$i+1]??null)!==$phase
            ||(string)$wpdb->get_var($wpdb->prepare('SELECT IS_USED_LOCK(%s)=CONNECTION_ID()',$lock))!=='1'||self::state()!==$s) throw new RuntimeException('Lost checkpoint');
        $s['attempt_phase']=$phase;self::saveState($s);
        return $s;
    }
    // A separately reviewed, short-lived server grant for the historical legacy reservation only.
    // No grant is shipped; configuration requires archive reconciliation and transport/provider approval.
    private static function canRecover(?array $s): bool {
        if ($s===null||$s['state']!=='reserved'||isset($s['attempt_phase'])||isset($s['range_end'])
            ||!self::authorizedTarget($s['target_pages']??self::INITIAL_PAGES)||time()<$s['at']+self::COOLDOWN
            ||!defined('BAKATA_DROPI_CATALOG_LEGACY_RECOVERY')) return false;
        $grant=BAKATA_DROPI_CATALOG_LEGACY_RECOVERY;
        return is_array($grant)&&is_int($grant['page']??null)&&$grant['page']===$s['pages']+1
            &&is_int($grant['expires_at']??null)&&$grant['expires_at']>time()&&$grant['expires_at']<=time()+86400
            &&is_string($grant['checkpoint_sha256']??null)
            &&hash_equals(hash('sha256',serialize($s)),$grant['checkpoint_sha256']);
    }
    // Separate, exact grant: two operator-confirmed five-row reads of ONE page.
    // No automatic second request or repeat; only the first success can admit the second.
    private static function splitPart(?array $s): int {
        if ($s===null||$s['state']!=='reserved'||isset($s['range_end'])
            ||!self::authorizedTarget($s['target_pages']??self::INITIAL_PAGES)||time()<$s['at']+self::COOLDOWN
            ||!defined('BAKATA_DROPI_CATALOG_SPLIT_RECOVERY')) return 0;
        $g=BAKATA_DROPI_CATALOG_SPLIT_RECOVERY;
        if (!is_array($g)||!is_int($g['page']??null)||$g['page']!==$s['pages']+1
            ||!is_int($g['expires_at']??null)||$g['expires_at']<=time()||$g['expires_at']>time()+86400
            ||!is_string($g['checkpoint_sha256']??null)||preg_match('/\\A[a-f0-9]{64}\\z/D',$g['checkpoint_sha256'])!==1) return 0;
        if (!isset($s['split_stage'])&&($s['attempt_phase']??null)==='provider-unconfirmed'
            &&hash_equals(hash('sha256',serialize($s)),$g['checkpoint_sha256'])) return 1;
        if (($s['attempt_phase']??null)==='split-first-confirmed'&&isset($s['split_stage'])
            &&hash_equals(hash('sha256',serialize($g)),$s['split_stage']['grant'])) return 2;
        return 0;
    }
    private static function providerFailure($r): string {
        if ($r==='No se pudo consultar el catálogo.') return 'transport';
        if ($r==='Integración de catálogo no disponible.') return 'integration';
        if ($r==='Respuesta de catálogo no válida.') return 'invalid-response';
        if (is_string($r)&&preg_match('/\\AConsulta de catálogo rechazada \\(HTTP ([1-5][0-9]{2})\\)\\.\\z/D',$r,$m)) return 'http-'.$m[1];
        return 'unclassified';
    }
    private static function decodeRows(array $rows,int $at): array {
        $payload=wp_json_encode(['schema'=>'bakata-dropify-visible-v1','captured_at'=>gmdate('Y-m-d\\TH:i:s',$at).'.000Z','rows'=>$rows],JSON_UNESCAPED_UNICODE);
        return \Bakata\Core\Intelligence\VisibleCatalogPanel::decode($payload,time());
    }
    // A selected range has an independent cursor. Coverage is a set, not a high-water mark.
    // Previously uncertain pages stay blocked; a new range is never a retry of them.
    private static function validateFlexible(array $s): array {
        if (($s['owner']??null)!==get_current_user_id()||($s['target_pages']??null)!==self::FULL_PAGES
            ||!is_int($s['at']??null)||!in_array($s['state']??null,['ready','reserved','done'],true)
            ||!is_array($s['ids']??null)||!array_is_list($s['ids'])||count($s['ids'])>10000
            ||!is_array($s['covered']??null)||!array_is_list($s['covered'])||count($s['covered'])>self::FULL_PAGES
            ||($s['pages']??null)!==count($s['covered'])
            ||!is_array($s['blocked']??null)||count($s['blocked'])>self::FULL_PAGES
            ||!is_int($s['range_start']??null)||!is_int($s['range_end']??null)||!is_int($s['cursor']??null)
            ||$s['range_start']<1||$s['range_end']>self::FULL_PAGES||$s['range_start']>$s['range_end']
            ||$s['cursor']<$s['range_start']||$s['cursor']>$s['range_end']+1||!is_bool($s['paused']??null)
            ||!is_int($s['last_page']??null)||$s['last_page']<0||$s['last_page']>self::FULL_PAGES
            ||($s['last_page']!==0&&!in_array($s['last_page'],$s['covered'],true))
            ||($s['state']!=='done'&&$s['cursor']>$s['range_end'])
            ||($s['paused']&&$s['state']!=='ready')) throw new RuntimeException('Flexible checkpoint');
        $prior=0;
        foreach ($s['ids'] as $id) {
            if (!is_string($id)||preg_match('/\A[1-9][0-9]{0,11}\z/D',$id)!==1||(int)$id<=$prior) throw new RuntimeException('Flexible identities');
            $prior=(int)$id;
        }
        $prior=0;
        foreach ($s['covered'] as $page) {
            if (!is_int($page)||$page<=$prior||$page>self::FULL_PAGES) throw new RuntimeException('Flexible coverage');
            $prior=$page;
        }
        foreach ($s['blocked'] as $page=>$failure) {
            if (!is_int($page)||$page<1||$page>self::FULL_PAGES||!is_array($failure)
                ||!in_array($failure['phase']??null,array_merge(self::ATTEMPT_PHASES,['legacy-unknown','split-first-confirmed']),true)
                ||!is_int($failure['at']??null)
                ||(!is_null($failure['code']??null)&&(!is_string($failure['code'])||preg_match('/\A(?:transport|integration|invalid-response|unclassified|http-[1-5][0-9]{2})\z/D',$failure['code'])!==1))) throw new RuntimeException('Flexible blocked page');
        }
        $deferredPage=null;
        if (array_key_exists('deferred_split',$s)) {
            $d=$s['deferred_split'];
            if (!is_array($d)||count($d)!==3||!is_int($d['page']??null)||!is_int($d['prior_id']??null)
                ||$d['prior_id']<0||($d['prior_id']!==0&&!in_array((string)$d['prior_id'],$s['ids'],true))
                ||!isset($s['blocked'][$d['page']])||in_array($d['page'],$s['covered'],true)) throw new RuntimeException('Deferred split binding');
            $deferredPage=$d['page'];
            self::validateSplitStage($d['stage']??null,$d['prior_id']);
            $f=$s['blocked'][$deferredPage];
            if (!(($f['phase']==='provider-unconfirmed'&&($f['code']??null)==='transport')
                ||($f['phase']==='split-first-confirmed'&&($f['code']??null)===null))) throw new RuntimeException('Deferred split phase');
        }
        if (array_key_exists('deferred_attempt',$s)) {
            if (!isset($s['deferred_split'])||array_key_exists('split_stage',$s)||array_key_exists('attempt_phase',$s)) throw new RuntimeException('Deferred attempt binding');
            $a=$s['deferred_attempt'];$keys=['grant','deferred_sha256','phase','started_at','code','second'];
            if (!is_array($a)||count($a)!==count($keys)||array_diff($keys,array_keys($a))!==[]
                ||!is_string($a['grant'])||preg_match('/\A[a-f0-9]{64}\z/D',$a['grant'])!==1
                ||!is_string($a['deferred_sha256'])||!hash_equals(hash('sha256',serialize($s['deferred_split'])),$a['deferred_sha256'])
                ||!in_array($a['phase'],self::ATTEMPT_PHASES,true)
                ||!is_int($a['started_at'])||$a['started_at']<1||$a['started_at']>time()
                ||(!is_null($a['code'])&&(!is_string($a['code'])||preg_match('/\A(?:transport|integration|invalid-response|unclassified|http-[1-5][0-9]{2})\z/D',$a['code'])!==1))
                ||($a['code']!==null&&$a['phase']!=='provider-unconfirmed')
                ||($a['phase']==='provider-unconfirmed'?$a['second']!==null:$a['second']===null)) throw new RuntimeException('Deferred attempt');
            if ($a['second']!==null) {
                if (!is_array($a['second'])||($a['second']['grant']??null)!==$a['grant']) throw new RuntimeException('Deferred attempt half');
                self::validateSplitStage($a['second'],(int)end($s['deferred_split']['stage']['ids']));
            }
        }
        if (array_key_exists('blocked_attempt',$s)) {
            $a=$s['blocked_attempt'];$keys=['grant','page','blocked_sha256','phase','started_at','code','stage'];
            if (!is_array($a)||count($a)!==count($keys)||array_diff($keys,array_keys($a))!==[]
                ||!is_string($a['grant'])||preg_match('/\A[a-f0-9]{64}\z/D',$a['grant'])!==1
                ||!is_string($a['blocked_sha256'])||preg_match('/\A[a-f0-9]{64}\z/D',$a['blocked_sha256'])!==1
                ||!is_int($a['page'])||$a['page']<1||$a['page']>self::FULL_PAGES||!isset($s['blocked'][$a['page']])
                ||in_array($a['page'],$s['covered'],true)||$a['page']===$deferredPage
                ||!hash_equals(hash('sha256',serialize($s['blocked'][$a['page']])),$a['blocked_sha256'])
                ||!in_array($a['phase'],self::ATTEMPT_PHASES,true)
                ||!is_int($a['started_at'])||$a['started_at']<1||$a['started_at']>time()
                ||(!is_null($a['code'])&&(!is_string($a['code'])||preg_match('/\A(?:transport|integration|invalid-response|unclassified|http-[1-5][0-9]{2})\z/D',$a['code'])!==1))
                ||($a['code']!==null&&$a['phase']!=='provider-unconfirmed')
                ||($a['phase']==='provider-unconfirmed'?$a['stage']!==null:$a['stage']===null)) throw new RuntimeException('Blocked attempt');
            if ($a['stage']!==null) {
                if (!is_array($a['stage'])||($a['stage']['grant']??null)!==$a['grant']) throw new RuntimeException('Blocked attempt stage');
                self::validateRetryStage($a['stage']);
            }
        }
        foreach ($s['blocked'] as $page=>$failure) {
            if ($failure['phase']==='split-first-confirmed'&&$page!==$deferredPage) throw new RuntimeException('Missing deferred split');
        }
        if ($s['state']==='reserved'&&!isset($s['blocked'][$s['cursor']])) throw new RuntimeException('Flexible reservation');
        if ($s['state']!=='reserved'&&$s['state']!=='done'&&isset($s['blocked'][$s['cursor']])) throw new RuntimeException('Flexible cursor blocked');
        return $s;
    }
    private static function flexible($s): bool {return ($s['version']??null)===2;}
    // A separately reviewed deferral grant is bound to the exact reconciled checkpoint.
    // No grant is shipped. This is not authorization to inspect or deploy on a host.
    private static function canDeferSplit(array $s): bool {
        if (!isset($s['split_stage'])||$s['state']!=='reserved'
            ||!defined('BAKATA_DROPI_CATALOG_DEFER_SPLIT_AUTHORIZED')) return false;
        $phase=$s['attempt_phase']??null;$code=$s['provider_failure']??null;
        if (!(($phase==='provider-unconfirmed'&&$code==='transport')
            ||($phase==='split-first-confirmed'&&$code===null))) return false;
        // Do not abandon a still-live matching split recovery, even during cooldown.
        if (defined('BAKATA_DROPI_CATALOG_SPLIT_RECOVERY')) {
            $old=BAKATA_DROPI_CATALOG_SPLIT_RECOVERY;
            if (is_array($old)&&($old['page']??null)===$s['pages']+1
                &&is_int($old['expires_at']??null)&&$old['expires_at']>time()
                &&hash_equals(hash('sha256',serialize($old)),$s['split_stage']['grant'])) return false;
        }
        $g=BAKATA_DROPI_CATALOG_DEFER_SPLIT_AUTHORIZED;
        return is_array($g)&&($g['page']??null)===$s['pages']+1
            &&is_int($g['expires_at']??null)&&$g['expires_at']>time()&&$g['expires_at']<=time()+86400
            &&is_string($g['checkpoint_sha256']??null)&&hash_equals(hash('sha256',serialize($s)),$g['checkpoint_sha256']);
    }
    // Pure predicate: status must stay readable without a grant and never mutate the checkpoint.
    // The exact grant plus the attempt binding is the only permission; blocked pages can only deny.
    private static function canCompleteDeferred(array $s): bool {
        try {
            if (!self::flexible($s)||$s['state']==='reserved'||time()<$s['at']+self::COOLDOWN
                ||!self::fullAuthorized()||!isset($s['deferred_split'])
                ||!defined('BAKATA_DROPI_CATALOG_DEFERRED_COMPLETION')) return false;
            $page=$s['deferred_split']['page'];
            if (in_array($page,$s['covered'],true)) return false;
            $failure=$s['blocked'][$page]??null;
            if (!is_array($failure)||$failure['phase']!=='provider-unconfirmed'||($failure['code']??null)!=='transport') return false;
            $stop=['http-401','http-403','http-429','integration'];
            foreach ($s['blocked'] as $blocked) if (in_array($blocked['code']??null,$stop,true)) return false;
            if (defined('BAKATA_DROPI_CATALOG_SPLIT_RECOVERY')) {
                $old=BAKATA_DROPI_CATALOG_SPLIT_RECOVERY;
                if (is_array($old)&&($old['page']??null)===$page&&is_int($old['expires_at']??null)&&$old['expires_at']>time()
                    &&hash_equals(hash('sha256',serialize($old)),$s['deferred_split']['stage']['grant'])) return false;
            }
            $g=BAKATA_DROPI_CATALOG_DEFERRED_COMPLETION;
            $keys=['page','expires_at','checkpoint_sha256','transport_verified'];
            if (!is_array($g)||count($g)!==count($keys)||array_diff($keys,array_keys($g))!==[]
                ||!is_int($g['page']??null)||$g['page']!==$page||($g['transport_verified']??null)!==true
                ||!is_int($g['expires_at']??null)||$g['expires_at']<=time()||$g['expires_at']>time()+86400
                ||!is_string($g['checkpoint_sha256']??null)||preg_match('/\A[a-f0-9]{64}\z/D',$g['checkpoint_sha256'])!==1) return false;
            $grantHash=hash('sha256',serialize($g));
            $a=$s['deferred_attempt']??null;
            if ($a===null) return hash_equals(hash('sha256',serialize($s)),$g['checkpoint_sha256']);
            if (in_array($a['code']??null,$stop,true)) return false;
            if ($a['phase']==='provider-unconfirmed') {
                // Same grant never retries an uncertain read; a new grant restarts from the exact checkpoint.
                if (hash_equals($grantHash,$a['grant'])) return false;
                return hash_equals(hash('sha256',serialize($s)),$g['checkpoint_sha256']);
            }
            // From projection onward only the same grant may resume: never re-read or replace the durable half.
            return hash_equals($grantHash,$a['grant'])
                &&hash_equals(hash('sha256',serialize($s['deferred_split'])),$a['deferred_sha256']);
        } catch (Throwable $e) { return false; }
    }
    private static function advanceDeferred(array $s,string $phase,string $lock): array {
        global $wpdb;
        $i=array_search($s['deferred_attempt']['phase']??null,self::ATTEMPT_PHASES,true);
        if ($i===false||(self::ATTEMPT_PHASES[$i+1]??null)!==$phase
            ||(string)$wpdb->get_var($wpdb->prepare('SELECT IS_USED_LOCK(%s)=CONNECTION_ID()',$lock))!=='1'
            ||self::state()!==$s) throw new RuntimeException('Lost checkpoint');
        $s['deferred_attempt']['phase']=$phase;$s['at']=time();
        self::validateFlexible($s);self::saveState($s);
        return $s;
    }
    // One-shot completion of the durable deferred half. The stored capture times are used for
    // every decode; time() is never a substitute, or a resume would silently write new observations.
    private static function completeDeferred(array $s,string $lock): array {
        global $wpdb;
        if (!self::canCompleteDeferred($s)) throw new RuntimeException('Deferred completion not eligible');
        $page=$s['deferred_split']['page'];
        if (self::rangePage($_POST['expected_page']??null)!==$page
            ||($_POST['confirm']??null)!=='deferred-'.$page) throw new RuntimeException('Deferred confirmation');
        if (!class_exists('JPIODFW_ProductsModel')||!class_exists('Bakata\Core\Intelligence\VisibleCatalogPanel')) throw new RuntimeException('Unavailable');
        $g=BAKATA_DROPI_CATALOG_DEFERRED_COMPLETION;
        $grantHash=hash('sha256',serialize($g));
        $attempt=$s['deferred_attempt']??null;
        if ($attempt===null||($attempt['phase']==='provider-unconfirmed'&&!hash_equals($grantHash,$attempt['grant']))) {
            // Consume the grant before the remote read. A failure leaves phase and code durable.
            $s['deferred_attempt']=['grant'=>$grantHash,'deferred_sha256'=>hash('sha256',serialize($s['deferred_split'])),
                'phase'=>'provider-unconfirmed','started_at'=>time(),'code'=>null,'second'=>null];
            $s['at']=time();
            self::validateFlexible($s);self::saveState($s);
            $last=(string)end($s['deferred_split']['stage']['ids']);
            $r=JPIODFW_ProductsModel::GetInstance()->getProducts(self::HALF,($page-1)*self::PAGE_SIZE+self::HALF,'','id','asc',null,null,null,null,null,self::STORE,[]);
            if (!is_array($r)||($r['isSuccess']??null)!==true||!is_array($r['objects']??null)) {
                if ((string)$wpdb->get_var($wpdb->prepare('SELECT IS_USED_LOCK(%s)=CONNECTION_ID()',$lock))==='1'&&self::state()===$s) {
                    $s['deferred_attempt']['code']=self::providerFailure($r);$s['at']=time();self::saveState($s);
                }
                throw new RuntimeException('Provider');
            }
            $captured=time();
            // A short, unordered or undecodable second half is not a new durable state:
            // the attempt stays provider/code=null/second=null and only a new grant can restart it.
            $half=self::project($r['objects'],$last);
            if (count($half['ids'])!==self::HALF) throw new RuntimeException('Incomplete deferred');
            self::decodeRows($half['rows'],$captured);
            if ((string)$wpdb->get_var($wpdb->prepare('SELECT IS_USED_LOCK(%s)=CONNECTION_ID()',$lock))!=='1'||self::state()!==$s) throw new RuntimeException('Lost checkpoint');
            $s['deferred_attempt']['second']=['grant'=>$grantHash,'captured_at'=>$captured,'ids'=>$half['ids'],'rows'=>$half['rows']];
            $s['deferred_attempt']['phase']='projection-unconfirmed';$s['at']=time();
            self::validateFlexible($s);self::saveState($s);
        }
        if ($s['deferred_attempt']['phase']==='projection-unconfirmed') $s=self::advanceDeferred($s,'archive-unconfirmed',$lock);
        // Exactly one batch: both halves, their own stored capture times, exact count and uniqueness.
        $stage=$s['deferred_split']['stage'];$second=$s['deferred_attempt']['second'];
        $ids=array_merge($stage['ids'],$second['ids']);
        if (count($ids)!==self::PAGE_SIZE||count(array_unique($ids))!==self::PAGE_SIZE) throw new RuntimeException('Deferred identities');
        $prior=0;
        foreach ($ids as $id) {if ((int)$id<=$prior) throw new RuntimeException('Deferred order');$prior=(int)$id;}
        $identities=[];
        foreach (array_merge($stage['rows'],$second['rows']) as $row) {
            $key=hash('sha256',json_encode([$row['store'],(string)$row['external_id']],JSON_THROW_ON_ERROR));
            if (isset($identities[$key])) throw new RuntimeException('Deferred identity duplicate');
            $identities[$key]=true;
        }
        $rows=array_merge(self::decodeRows($stage['rows'],$stage['captured_at']),self::decodeRows($second['rows'],$second['captured_at']));
        if (count($rows)!==self::PAGE_SIZE) throw new RuntimeException('Deferred archive');
        $saved=\Bakata\Core\Intelligence\VisibleCatalogPanel::persist($rows,get_current_user_id());
        if (($saved['inserted']??0)+($saved['replayed']??0)!==self::PAGE_SIZE) throw new RuntimeException('Persistence');
        if ($s['deferred_attempt']['phase']==='archive-unconfirmed') $s=self::advanceDeferred($s,'checkpoint-unconfirmed',$lock);
        // Single atomic close: coverage, IDs, derived pages and removal of block/deferral/attempt.
        if (in_array($page,$s['covered'],true)) throw new RuntimeException('Already covered');
        $covered=array_values(array_unique(array_merge($s['covered'],[$page])));sort($covered,SORT_NUMERIC);
        if (count($covered)!==$s['pages']+1) throw new RuntimeException('Coverage');
        $merged=array_values(array_unique(array_merge($s['ids'],$ids),SORT_STRING));sort($merged,SORT_NUMERIC);
        if (count($merged)>10000) throw new RuntimeException('Unique limit');
        $s['covered']=$covered;$s['ids']=$merged;$s['pages']=count($covered);$s['last_page']=max($s['last_page'],$page);
        unset($s['blocked'][$page],$s['deferred_split'],$s['deferred_attempt']);
        $s['at']=time();
        self::validateFlexible($s);self::saveState($s);
        return $s;
    }
    // Pure predicate for the bounded 607 reconciliation: exact grant plus the exact
    // canonical candidate list, disjoint from the deduplicated union. No I/O here:
    // status stays readable without a grant and never mutates the checkpoint.
    private static function canCompleteDeferredReconciliation(array $s): bool {
        try {
            if (!self::flexible($s)||$s['state']==='reserved'||time()<$s['at']+self::COOLDOWN
                ||!self::fullAuthorized()||!isset($s['deferred_split'])
                ||!defined('BAKATA_DROPI_CATALOG_DEFERRED_RECONCILIATION')) return false;
            $page=$s['deferred_split']['page'];
            if ($page!==607||in_array($page,$s['covered'],true)) return false;
            $failure=$s['blocked'][$page]??null;
            if (!is_array($failure)||$failure['phase']!=='provider-unconfirmed'||($failure['code']??null)!=='transport') return false;
            $stop=['http-401','http-403','http-429','integration'];
            foreach ($s['blocked'] as $blocked) if (in_array($blocked['code']??null,$stop,true)) return false;
            if (defined('BAKATA_DROPI_CATALOG_SPLIT_RECOVERY')) {
                $old=BAKATA_DROPI_CATALOG_SPLIT_RECOVERY;
                if (is_array($old)&&($old['page']??null)===$page&&is_int($old['expires_at']??null)&&$old['expires_at']>time()
                    &&hash_equals(hash('sha256',serialize($old)),$s['deferred_split']['stage']['grant'])) return false;
            }
            $g=BAKATA_DROPI_CATALOG_DEFERRED_RECONCILIATION;
            $keys=['page','expires_at','checkpoint_sha256','transport_verified','candidate_ids'];
            if (!is_array($g)||count($g)!==count($keys)||array_diff($keys,array_keys($g))!==[]
                ||!is_int($g['page']??null)||$g['page']!==$page||($g['transport_verified']??null)!==true
                ||!is_int($g['expires_at']??null)||$g['expires_at']<=time()||$g['expires_at']>time()+86400
                ||!is_string($g['checkpoint_sha256']??null)||preg_match('/\A[a-f0-9]{64}\z/D',$g['checkpoint_sha256'])!==1) return false;
            $candidates=$g['candidate_ids']??null;
            if (!is_array($candidates)||!array_is_list($candidates)||count($candidates)!==self::PAGE_SIZE) return false;
            $prior=0;
            foreach ($candidates as $id) {
                if (!is_string($id)||preg_match('/\A[1-9][0-9]{0,11}\z/D',$id)!==1||(int)$id<=$prior) return false;
                $prior=(int)$id;
            }
            if ($candidates!==self::RECONCILIATION_IDS) return false;
            if (array_slice($candidates,0,self::HALF)!==$s['deferred_split']['stage']['ids']) return false;
            foreach ($candidates as $id) if (in_array($id,$s['ids'],true)) return false;
            $grantHash=hash('sha256',serialize($g));
            $a=$s['deferred_attempt']??null;
            if ($a===null) return hash_equals(hash('sha256',serialize($s)),$g['checkpoint_sha256']);
            if (in_array($a['code']??null,$stop,true)) return false;
            if ($a['phase']==='provider-unconfirmed') {
                // Same grant never retries an uncertain assembly; a new grant restarts
                // from the exact checkpoint. This branch never reads the provider.
                if (hash_equals($grantHash,$a['grant'])) return false;
                return hash_equals(hash('sha256',serialize($s)),$g['checkpoint_sha256']);
            }
            // From projection onward only the same grant may resume the durable half.
            return hash_equals($grantHash,$a['grant'])
                &&hash_equals(hash('sha256',serialize($s['deferred_split'])),$a['deferred_sha256'])
                &&($a['second']['ids']??null)===array_slice(self::RECONCILIATION_IDS,self::HALF);
        } catch (Throwable $e) { return false; }
    }
    // Bounded reconciliation: the second half is assembled fail-closed from verified
    // archived rows (never a provider read), made durable, then the same atomic close
    // as completeDeferred applies: one batch, stored capture times, exact ten.
    private static function completeDeferredReconciliation(array $s,string $lock): array {
        global $wpdb;
        if (!self::canCompleteDeferredReconciliation($s)) throw new RuntimeException('Deferred reconciliation not eligible');
        $page=$s['deferred_split']['page'];
        if (self::rangePage($_POST['expected_page']??null)!==$page
            ||($_POST['confirm']??null)!=='deferred-'.$page) throw new RuntimeException('Deferred confirmation');
        if (!class_exists('Bakata\Core\Intelligence\VisibleCatalogPanel')) throw new RuntimeException('Unavailable');
        $g=BAKATA_DROPI_CATALOG_DEFERRED_RECONCILIATION;
        $grantHash=hash('sha256',serialize($g));
        $attempt=$s['deferred_attempt']??null;
        if ($attempt===null||($attempt['phase']==='provider-unconfirmed'&&!hash_equals($grantHash,$attempt['grant']))) {
            // Consume the grant before assembly. A missing or corrupt archived row
            // leaves phase provider-unconfirmed/second=null and only a new grant restarts.
            $s['deferred_attempt']=['grant'=>$grantHash,'deferred_sha256'=>hash('sha256',serialize($s['deferred_split'])),
                'phase'=>'provider-unconfirmed','started_at'=>time(),'code'=>null,'second'=>null];
            $s['at']=time();
            self::validateFlexible($s);self::saveState($s);
            $secondIds=array_slice(self::RECONCILIATION_IDS,self::HALF);
            $rows=[];
            foreach ($secondIds as $id) {
                $row=\Bakata\Core\Intelligence\VisibleCatalogPanel::archivedCandidateRow($id);
                if ($row===null||($row['external_id']??null)!==$id) throw new RuntimeException('Reconciliation archive');
                $rows[]=$row;
            }
            $captured=time();
            self::decodeRows($rows,$captured);
            if ((string)$wpdb->get_var($wpdb->prepare('SELECT IS_USED_LOCK(%s)=CONNECTION_ID()',$lock))!=='1'||self::state()!==$s) throw new RuntimeException('Lost checkpoint');
            $s['deferred_attempt']['second']=['grant'=>$grantHash,'captured_at'=>$captured,'ids'=>$secondIds,'rows'=>$rows];
            $s['deferred_attempt']['phase']='projection-unconfirmed';$s['at']=time();
            self::validateFlexible($s);self::saveState($s);
        }
        if ($s['deferred_attempt']['phase']==='projection-unconfirmed') $s=self::advanceDeferred($s,'archive-unconfirmed',$lock);
        // Exactly one batch: both halves, their own stored capture times, exact count and uniqueness.
        $stage=$s['deferred_split']['stage'];$second=$s['deferred_attempt']['second'];
        $ids=array_merge($stage['ids'],$second['ids']);
        if ($ids!==self::RECONCILIATION_IDS) throw new RuntimeException('Deferred reconciliation identities');
        if (count($ids)!==self::PAGE_SIZE||count(array_unique($ids))!==self::PAGE_SIZE) throw new RuntimeException('Deferred identities');
        $prior=0;
        foreach ($ids as $id) {if ((int)$id<=$prior) throw new RuntimeException('Deferred order');$prior=(int)$id;}
        $identities=[];
        foreach (array_merge($stage['rows'],$second['rows']) as $row) {
            $key=hash('sha256',json_encode([$row['store'],(string)$row['external_id']],JSON_THROW_ON_ERROR));
            if (isset($identities[$key])) throw new RuntimeException('Deferred identity duplicate');
            $identities[$key]=true;
        }
        $rows=array_merge(self::decodeRows($stage['rows'],$stage['captured_at']),self::decodeRows($second['rows'],$second['captured_at']));
        if (count($rows)!==self::PAGE_SIZE) throw new RuntimeException('Deferred archive');
        $saved=\Bakata\Core\Intelligence\VisibleCatalogPanel::persist($rows,get_current_user_id());
        if (($saved['inserted']??0)+($saved['replayed']??0)!==self::PAGE_SIZE) throw new RuntimeException('Persistence');
        if ($s['deferred_attempt']['phase']==='archive-unconfirmed') $s=self::advanceDeferred($s,'checkpoint-unconfirmed',$lock);
        // Single atomic close: coverage, IDs, derived pages and removal of block/deferral/attempt.
        if (in_array($page,$s['covered'],true)) throw new RuntimeException('Already covered');
        $covered=array_values(array_unique(array_merge($s['covered'],[$page])));sort($covered,SORT_NUMERIC);
        if (count($covered)!==$s['pages']+1) throw new RuntimeException('Coverage');
        $merged=array_values(array_unique(array_merge($s['ids'],$ids),SORT_STRING));sort($merged,SORT_NUMERIC);
        if (count($merged)>10000) throw new RuntimeException('Unique limit');
        $s['covered']=$covered;$s['ids']=$merged;$s['pages']=count($covered);$s['last_page']=max($s['last_page'],$page);
        unset($s['blocked'][$page],$s['deferred_split'],$s['deferred_attempt']);
        $s['at']=time();
        self::validateFlexible($s);self::saveState($s);
        return $s;
    }
    private static function retryCandidate(array $s): ?int {
        if (isset($s['blocked_attempt'])) return is_int($s['blocked_attempt']['page']??null)?$s['blocked_attempt']['page']:null;
        if (!defined('BAKATA_DROPI_CATALOG_BLOCKED_RETRY')) return null;
        $g=BAKATA_DROPI_CATALOG_BLOCKED_RETRY;
        return is_array($g)&&is_int($g['page']??null)?$g['page']:null;
    }
    // Pure predicate for one generic blocked page, mirror of canCompleteDeferred without a stored half.
    // The grant is bound to the exact checkpoint; a consumed grant never re-reads from provider-unconfirmed.
    private static function canRetryBlocked(array $s): bool {
        try {
            if (!self::flexible($s)||$s['state']==='reserved'||time()<$s['at']+self::COOLDOWN
                ||!self::fullAuthorized()||!defined('BAKATA_DROPI_CATALOG_BLOCKED_RETRY')) return false;
            $page=self::retryCandidate($s);
            if ($page===null||in_array($page,$s['covered'],true)) return false;
            if (isset($s['deferred_split'])&&$page===$s['deferred_split']['page']) return false;
            $failure=$s['blocked'][$page]??null;
            if (!is_array($failure)||$failure['phase']!=='provider-unconfirmed'||($failure['code']??null)!=='transport') return false;
            $stop=['http-401','http-403','http-429','integration'];
            foreach ($s['blocked'] as $blocked) if (in_array($blocked['code']??null,$stop,true)) return false;
            $g=BAKATA_DROPI_CATALOG_BLOCKED_RETRY;
            $keys=['page','expires_at','checkpoint_sha256','transport_verified'];
            if (!is_array($g)||count($g)!==count($keys)||array_diff($keys,array_keys($g))!==[]
                ||!is_int($g['page']??null)||$g['page']!==$page||($g['transport_verified']??null)!==true
                ||!is_int($g['expires_at']??null)||$g['expires_at']<=time()||$g['expires_at']>time()+86400
                ||!is_string($g['checkpoint_sha256']??null)||preg_match('/\A[a-f0-9]{64}\z/D',$g['checkpoint_sha256'])!==1) return false;
            $grantHash=hash('sha256',serialize($g));
            $a=$s['blocked_attempt']??null;
            if ($a===null) return hash_equals(hash('sha256',serialize($s)),$g['checkpoint_sha256']);
            if (!is_string($a['grant']??null)||in_array($a['code']??null,$stop,true)) return false;
            if ($a['phase']==='provider-unconfirmed') {
                if (hash_equals($grantHash,$a['grant'])) return false;
                return hash_equals(hash('sha256',serialize($s)),$g['checkpoint_sha256']);
            }
            return hash_equals($grantHash,$a['grant'])
                &&is_string($a['blocked_sha256']??null)
                &&hash_equals(hash('sha256',serialize($s['blocked'][$page])),$a['blocked_sha256']);
        } catch (Throwable $e) { return false; }
    }
    private static function advanceBlockedAttempt(array $s,string $phase,string $lock): array {
        global $wpdb;
        $i=array_search($s['blocked_attempt']['phase']??null,self::ATTEMPT_PHASES,true);
        if ($i===false||(self::ATTEMPT_PHASES[$i+1]??null)!==$phase
            ||(string)$wpdb->get_var($wpdb->prepare('SELECT IS_USED_LOCK(%s)=CONNECTION_ID()',$lock))!=='1'
            ||self::state()!==$s) throw new RuntimeException('Lost checkpoint');
        $s['blocked_attempt']['phase']=$phase;$s['at']=time();
        self::validateFlexible($s);self::saveState($s);
        return $s;
    }
    // One-shot generic retry: consume the grant durably, then exactly one full-page read.
    // blocked[page] is removed only in the same save that adds coverage, never before the archive.
    private static function retryBlocked(array $s,string $lock): array {
        global $wpdb;
        if (!self::canRetryBlocked($s)) throw new RuntimeException('Blocked retry not eligible');
        $page=self::retryCandidate($s);
        if ($page===null) throw new RuntimeException('Blocked retry not eligible');
        if (self::rangePage($_POST['expected_page']??null)!==$page
            ||($_POST['confirm']??null)!=='retry-blocked-'.$page) throw new RuntimeException('Blocked retry confirmation');
        if (!class_exists('JPIODFW_ProductsModel')||!class_exists('Bakata\Core\Intelligence\VisibleCatalogPanel')) throw new RuntimeException('Unavailable');
        $g=BAKATA_DROPI_CATALOG_BLOCKED_RETRY;
        $grantHash=hash('sha256',serialize($g));
        $attempt=$s['blocked_attempt']??null;
        if ($attempt===null||($attempt['phase']==='provider-unconfirmed'&&!hash_equals($grantHash,$attempt['grant']))) {
            // Consume the grant before the remote read. A failure leaves phase and code durable.
            $s['blocked_attempt']=['grant'=>$grantHash,'page'=>$page,'blocked_sha256'=>hash('sha256',serialize($s['blocked'][$page])),
                'phase'=>'provider-unconfirmed','started_at'=>time(),'code'=>null,'stage'=>null];
            $s['at']=time();
            self::validateFlexible($s);self::saveState($s);
            $r=JPIODFW_ProductsModel::GetInstance()->getProducts(self::PAGE_SIZE,($page-1)*self::PAGE_SIZE,'','id','asc',null,null,null,null,null,self::STORE,[]);
            if (!is_array($r)||($r['isSuccess']??null)!==true||!is_array($r['objects']??null)) {
                if ((string)$wpdb->get_var($wpdb->prepare('SELECT IS_USED_LOCK(%s)=CONNECTION_ID()',$lock))==='1'&&self::state()===$s) {
                    $s['blocked_attempt']['code']=self::providerFailure($r);$s['at']=time();self::saveState($s);
                }
                throw new RuntimeException('Provider');
            }
            $captured=time();
            // A short, unordered or undecodable full page is not a new durable state:
            // the attempt stays provider/code=null/stage=null and only a new grant can restart it.
            $full=self::project($r['objects'],null);
            if (count($full['ids'])!==self::PAGE_SIZE) throw new RuntimeException('Incomplete blocked retry');
            self::decodeRows($full['rows'],$captured);
            if ((string)$wpdb->get_var($wpdb->prepare('SELECT IS_USED_LOCK(%s)=CONNECTION_ID()',$lock))!=='1'||self::state()!==$s) throw new RuntimeException('Lost checkpoint');
            $s['blocked_attempt']['stage']=['grant'=>$grantHash,'captured_at'=>$captured,'ids'=>$full['ids'],'rows'=>$full['rows']];
            $s['blocked_attempt']['phase']='projection-unconfirmed';$s['at']=time();
            self::validateFlexible($s);self::saveState($s);
        }
        if ($s['blocked_attempt']['phase']==='projection-unconfirmed') $s=self::advanceBlockedAttempt($s,'archive-unconfirmed',$lock);
        // Exactly one batch from the durable stage, with its stored capture time, exact count and uniqueness.
        $stage=$s['blocked_attempt']['stage'];
        $ids=$stage['ids'];
        if (count($ids)!==self::PAGE_SIZE||count(array_unique($ids))!==self::PAGE_SIZE) throw new RuntimeException('Blocked retry identities');
        $prior=0;
        foreach ($ids as $id) {if ((int)$id<=$prior) throw new RuntimeException('Blocked retry order');$prior=(int)$id;}
        $identities=[];
        foreach ($stage['rows'] as $row) {
            $key=hash('sha256',json_encode([$row['store'],(string)$row['external_id']],JSON_THROW_ON_ERROR));
            if (isset($identities[$key])) throw new RuntimeException('Blocked retry identity duplicate');
            $identities[$key]=true;
        }
        $rows=self::decodeRows($stage['rows'],$stage['captured_at']);
        if (count($rows)!==self::PAGE_SIZE) throw new RuntimeException('Blocked retry archive');
        $saved=\Bakata\Core\Intelligence\VisibleCatalogPanel::persist($rows,get_current_user_id());
        if (($saved['inserted']??0)+($saved['replayed']??0)!==self::PAGE_SIZE) throw new RuntimeException('Persistence');
        if ($s['blocked_attempt']['phase']==='archive-unconfirmed') $s=self::advanceBlockedAttempt($s,'checkpoint-unconfirmed',$lock);
        // Single atomic close: coverage, IDs, derived pages and removal of block and attempt together.
        if (in_array($page,$s['covered'],true)) throw new RuntimeException('Already covered');
        $covered=array_values(array_unique(array_merge($s['covered'],[$page])));sort($covered,SORT_NUMERIC);
        if (count($covered)!==$s['pages']+1) throw new RuntimeException('Coverage');
        $merged=array_values(array_unique(array_merge($s['ids'],$ids),SORT_STRING));sort($merged,SORT_NUMERIC);
        if (count($merged)>10000) throw new RuntimeException('Unique limit');
        $s['covered']=$covered;$s['ids']=$merged;$s['pages']=count($covered);$s['last_page']=max($s['last_page'],$page);
        unset($s['blocked'][$page],$s['blocked_attempt']);
        $s['at']=time();
        self::validateFlexible($s);self::saveState($s);
        return $s;
    }
    private static function flexibleStart(?array $s): bool {
        if ($s===null||($s['target_pages']??null)!==self::FULL_PAGES||!self::fullAuthorized()) return false;
        // Do not turn range selection into bypass of provider auth/quota rejection.
        $stopCodes=['http-401','http-403','http-429','integration'];
        if (self::flexible($s)) {
            foreach ($s['blocked'] as $failure) if (in_array($failure['code']??null,$stopCodes,true)) return false;
            return $s['state']!=='ready'||$s['paused'];
        }
        if (in_array($s['provider_failure']??null,$stopCodes,true)) return false;
        return (!isset($s['split_stage'])||self::canDeferSplit($s))&&!self::canRecover($s)&&self::splitPart($s)===0
            &&(!self::activeRange($s)||$s['paused']);
    }
    private static function blockedPages(array $s): array {
        if (self::flexible($s)) return array_keys($s['blocked']);
        return $s['state']==='reserved'?[$s['pages']+1]:[];
    }
    private static function beginFlexible(array $s,int $from,int $to): array {
        if (!self::flexibleStart($s)||$from>$to||$to>self::FULL_PAGES) throw new RuntimeException('Range not eligible');
        foreach (self::blockedPages($s) as $page) if ($page>=$from&&$page<=$to) throw new RuntimeException('Range contains pending page');
        if (!self::flexible($s)) {
            $blocked=[];
            if ($s['state']==='reserved') $blocked[$s['pages']+1]=['phase'=>$s['attempt_phase']??'legacy-unknown','code'=>$s['provider_failure']??null,'at'=>$s['at']];
            $deferred=isset($s['split_stage'])?['page'=>$s['pages']+1,'prior_id'=>$s['ids']?(int)end($s['ids']):0,'stage'=>$s['split_stage']]:null;
            $s=['version'=>2,'owner'=>$s['owner'],'target_pages'=>self::FULL_PAGES,'pages'=>$s['pages'],'ids'=>$s['ids'],
                'at'=>$s['at'],'covered'=>$s['pages']?range(1,$s['pages']):[],'blocked'=>$blocked,'last_page'=>$s['pages']];
            if ($deferred!==null) $s['deferred_split']=$deferred;
        }
        $s['state']='ready';$s['range_start']=$from;$s['range_end']=$to;$s['cursor']=$from;$s['paused']=false;
        self::validateFlexible($s);self::saveState($s);return $s;
    }
    private static function flexibleState(array $s): array {
        $active=$s['state']==='ready'&&self::fullAuthorized();
        $failure=$s['state']==='reserved'?$s['blocked'][$s['cursor']]:null;
        $suggested=$s['cursor'];
        while ($suggested<=self::FULL_PAGES&&isset($s['blocked'][$suggested])) ++$suggested;
        if ($suggested>self::FULL_PAGES) $suggested=1;
        return ['state'=>$s['state'],'pages'=>$s['pages'],'unique'=>count($s['ids']),'target_pages'=>self::FULL_PAGES,
            'can_extend'=>false,'next_target'=>null,'last_ids'=>array_slice($s['ids'],-10),'authorization_required'=>!self::fullAuthorized(),
            'wait'=>max(0,self::COOLDOWN-(time()-$s['at'])),'range_start'=>$s['range_start'],'range_end'=>$s['range_end'],'paused'=>$s['paused'],
            'attempt_phase'=>$failure['phase']??null,'next_page'=>$s['cursor'],'max_end'=>self::FULL_PAGES,'can_start'=>self::flexibleStart($s),
            'can_resume'=>$active,'can_step'=>$active&&!$s['paused'],'can_recover'=>false,'recovery_part'=>0,'provider_failure'=>$failure['code']??null,'staged_count'=>isset($s['deferred_split'])?self::HALF:0,
            'can_complete'=>self::canCompleteDeferred($s)||self::canCompleteDeferredReconciliation($s),'complete_page'=>isset($s['deferred_split'])?$s['deferred_split']['page']:null,
            'complete_phase'=>$s['deferred_attempt']['phase']??null,
            'can_retry_blocked'=>self::canRetryBlocked($s),'retry_blocked_page'=>self::retryCandidate($s),'retry_page'=>self::retryCandidate($s),
            'retry_phase'=>$s['blocked_attempt']['phase']??null,
            'free_range'=>true,'editable_range'=>self::flexibleStart($s),'suggested_from'=>$suggested,'blocked_pages'=>self::blockedPages($s),
            'range_done'=>$s['cursor']-$s['range_start'],'last_page'=>$s['last_page']];
    }
    private static function flexiblePhase(array $s,string $phase,string $lock,?string $code=null): array {
        global $wpdb;
        if ((string)$wpdb->get_var($wpdb->prepare('SELECT IS_USED_LOCK(%s)=CONNECTION_ID()',$lock))!=='1'||self::state()!==$s) throw new RuntimeException('Lost checkpoint');
        $s['blocked'][$s['cursor']]=['phase'=>$phase,'code'=>$code,'at'=>$s['at']];
        self::saveState($s);return $s;
    }
    private static function flexibleStep(array $s,string $lock): array {
        global $wpdb;
        if ($s['state']!=='ready'||$s['paused']||!self::fullAuthorized()||time()<$s['at']+self::COOLDOWN
            ||isset($s['blocked'][$s['cursor']])) throw new RuntimeException('Not ready');
        self::assertRangeBinding($s);
        if (self::rangePage($_POST['expected_page']??null)!==$s['cursor']) throw new RuntimeException('Cursor changed');
        if (!class_exists('JPIODFW_ProductsModel')||!class_exists('Bakata\Core\Intelligence\VisibleCatalogPanel')) throw new RuntimeException('Unavailable');
        $s['state']='reserved';$s['at']=time();
        $s['blocked'][$s['cursor']]=['phase'=>'provider-unconfirmed','code'=>null,'at'=>$s['at']];
        self::saveState($s);
        $r=JPIODFW_ProductsModel::GetInstance()->getProducts(self::PAGE_SIZE,($s['cursor']-1)*self::PAGE_SIZE,'','id','asc',null,null,null,null,null,self::STORE,[]);
        if (!is_array($r)||($r['isSuccess']??null)!==true||!is_array($r['objects']??null)) {
            self::flexiblePhase($s,'provider-unconfirmed',$lock,self::providerFailure($r));
            throw new RuntimeException('Provider');
        }
        $s=self::flexiblePhase($s,'projection-unconfirmed',$lock);
        // Offset catalog is mutable. Validate ordering within each page; union IDs across pages.
        $page=self::project($r['objects'],null);
        $ids=array_values(array_unique(array_merge($s['ids'],$page['ids']),SORT_STRING));sort($ids,SORT_NUMERIC);
        if (count($ids)>10000) throw new RuntimeException('Unique limit');
        $s=self::flexiblePhase($s,'archive-unconfirmed',$lock);
        if ($page['rows']) {
            $saved=\Bakata\Core\Intelligence\VisibleCatalogPanel::persist(self::decodeRows($page['rows'],time()),get_current_user_id());
            if (($saved['inserted']??0)+($saved['replayed']??0)!==count($page['ids'])) throw new RuntimeException('Persistence');
        }
        $s=self::flexiblePhase($s,'checkpoint-unconfirmed',$lock);
        $s['ids']=$ids;
        $s['covered']=array_values(array_unique(array_merge($s['covered'],[$s['cursor']])));sort($s['covered'],SORT_NUMERIC);
        $s['pages']=count($s['covered']);$s['last_page']=$s['cursor'];
        unset($s['blocked'][$s['cursor']]);++$s['cursor'];$s['at']=time();
        $s['state']=$s['cursor']>$s['range_end']||count($page['ids'])<self::PAGE_SIZE?'done':'ready';
        self::validateFlexible($s);self::saveState($s);return $s;
    }
    private static function publicState(?array $s): array {
        if (self::flexible($s)) return self::flexibleState($s);
        $target=$s['target_pages']??self::INITIAL_PAGES;
        $active=self::activeRange($s);
        $resume=$active&&self::authorizedTarget($target);
        $nextTarget=self::startTarget($s);$part=self::splitPart($s);$edit=self::flexibleStart($s);
        return ['state'=>$s['state']??'new','pages'=>$s['pages']??0,'unique'=>count($s['ids']??[]),
            'target_pages'=>$target,'can_extend'=>self::nextTarget($s)!==null,'next_target'=>self::nextTarget($s),
            'last_ids'=>array_slice($s['ids']??[],-10),
            'authorization_required'=>(($s['target_pages']??0)===self::PAGES&&($s['pages']??0)===self::PAGES&&!self::extendedAuthorized())||(($s['target_pages']??0)===self::EXTENDED_PAGES&&($s['pages']??0)===self::EXTENDED_PAGES&&!self::fullAuthorized())||!self::authorizedTarget($target),
            'wait'=>max(0,self::COOLDOWN-(time()-($s['at']??0))),
            'range_start'=>$s['range_start']??null,'range_end'=>$s['range_end']??null,'paused'=>$s['paused']??false,
            'attempt_phase'=>($s['state']??null)==='reserved'?($s['attempt_phase']??'legacy-unknown'):null,
            'next_page'=>($s['pages']??0)+1,'max_end'=>$nextTarget??$target,'can_start'=>$nextTarget!==null||$edit,
            'can_resume'=>$resume,'can_step'=>$resume&&!($s['paused']??false),'can_recover'=>self::canRecover($s)||$part!==0,'recovery_part'=>$part,'provider_failure'=>$s['provider_failure']??null,'staged_count'=>isset($s['split_stage'])?self::HALF:0,
            'can_complete'=>false,'complete_page'=>null,'complete_phase'=>null,
            'can_retry_blocked'=>false,'retry_blocked_page'=>null,'retry_page'=>null,'retry_phase'=>null,
            'free_range'=>false,'editable_range'=>$edit,'suggested_from'=>min($target,($s['pages']??0)+($edit&&($s['state']??null)==='reserved'?2:1)),
            'blocked_pages'=>$s===null?[]:self::blockedPages($s),'range_done'=>max(0,($s['pages']??0)-($s['range_start']??1)+1),'last_page'=>$s['pages']??0];
    }
    public static function ajax(): void {
        if (!self::allowed()||($_SERVER['REQUEST_METHOD']??'')!=='POST'||!check_ajax_referer(self::ACTION,'nonce',false)) wp_send_json_error(['message'=>'Acceso denegado.'],403);
        $op=$_POST['op']??null;
        if (!in_array($op,['status','start','pause','resume','step','recover','retry-blocked'],true)) wp_send_json_error(['message'=>'Operación inválida.'],400);
        global $wpdb;
        $lock='bk_session_catalog_'.substr(hash('sha256',DB_NAME.':'.$wpdb->prefix),0,40);
        if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,0)',$lock))!=='1') wp_send_json_error(['message'=>'Captura ocupada.'],409);
        $error=false;$out=[];
        try {
            $s=self::state();
            if ($op==='status') { $out=self::publicState($s); }
            elseif ($op==='start'&&self::flexibleStart($s)) {
                $s=self::beginFlexible($s,self::rangePage($_POST['from_page']??null),self::rangePage($_POST['to_page']??null));$out=self::publicState($s);
            }
            elseif (self::flexible($s)) {
                if ($op==='pause'||$op==='resume') {
                    if ($s['state']!=='ready'||($op==='resume'&&!self::fullAuthorized())) throw new RuntimeException('Range not eligible');
                    self::assertRangeBinding($s);$s['paused']=$op==='pause';self::saveState($s);$out=self::publicState($s);
                } elseif ($op==='step') {
                    $s=self::flexibleStep($s,$lock);$out=self::publicState($s);
                } elseif ($op==='retry-blocked') {
                    $s=self::retryBlocked($s,$lock);$out=self::publicState($s);
                } elseif ($op==='recover') {
                    // Defining the reconciliation grant routes recover exclusively to the
                    // no-provider-read branch; remove it to use positional completion.
                    $s=defined('BAKATA_DROPI_CATALOG_DEFERRED_RECONCILIATION')?self::completeDeferredReconciliation($s,$lock):self::completeDeferred($s,$lock);$out=self::publicState($s);
                } else throw new RuntimeException('Operation not eligible');
            }
            elseif ($op==='start') {
                $target=self::startTarget($s);
                $from=self::rangePage($_POST['from_page']??null);
                $to=self::rangePage($_POST['to_page']??null);
                if ($target===null||!self::authorizedTarget($target)||$from!==($s['pages']??0)+1
                    ||$to<$from||$to>$target) throw new RuntimeException('Range not eligible');
                $new=$s===null;
                if ($new) $s=['version'=>1,'owner'=>get_current_user_id(),'pages'=>0,'ids'=>[],'at'=>0,'state'=>'ready'];
                $s['target_pages']=$target;$s['state']='ready';
                $s['range_start']=$from;$s['range_end']=$to;$s['paused']=false;
                if ($new) {
                    if (!add_option(self::OPTION,$s,'','no')||self::state()!==$s) throw new RuntimeException('Initialize');
                } else self::saveState($s);
                $out=self::publicState($s);
            }
            elseif ($op==='pause'||$op==='resume') {
                if (!self::activeRange($s)||($op==='resume'&&!self::authorizedTarget($s['target_pages']??self::INITIAL_PAGES))) throw new RuntimeException('Range not eligible');
                self::assertRangeBinding($s);
                $s['paused']=$op==='pause';self::saveState($s);
                $out=self::publicState($s);
            }
            elseif ($op==='retry-blocked') {
                throw new RuntimeException('Operation not eligible');
            }
            else {
                $part=0;
                if ($op==='recover') {
                    $part=self::splitPart($s);
                    if ($part!==0) {
                        if (($_POST['confirm']??null)!=='split-'.$part) throw new RuntimeException('Split confirmation');
                    } elseif (!self::canRecover($s)||($_POST['confirm']??null)!=='repeat-once') throw new RuntimeException('Recovery not eligible');
                } else {
                    if (!self::activeRange($s)||$s['paused']||!self::authorizedTarget($s['target_pages']??self::INITIAL_PAGES)
                        ||time()<$s['at']+self::COOLDOWN) throw new RuntimeException('Not ready');
                    self::assertRangeBinding($s);
                }
                if (self::rangePage($_POST['expected_page']??null)!==$s['pages']+1) throw new RuntimeException('Checkpoint changed');
                if (!class_exists('JPIODFW_ProductsModel')||!class_exists('Bakata\Core\Intelligence\VisibleCatalogPanel')) throw new RuntimeException('Unavailable');
                // Reserve before remote I/O; recording the phase also consumes the legacy grant.
                $s['state']='reserved';$s['at']=time();$s['attempt_phase']='provider-unconfirmed';unset($s['provider_failure']);self::saveState($s);
                $size=$part===0?self::PAGE_SIZE:self::HALF;
                $offset=$s['pages']*self::PAGE_SIZE+($part===2?self::HALF:0);
                $r=JPIODFW_ProductsModel::GetInstance()->getProducts($size,$offset,'','id','asc',null,null,null,null,null,self::STORE,[]);
                if (!is_array($r)||($r['isSuccess']??null)!==true||!is_array($r['objects']??null)) {
                    if ((string)$wpdb->get_var($wpdb->prepare('SELECT IS_USED_LOCK(%s)=CONNECTION_ID()',$lock))==='1'&&self::state()===$s) {
                        $s['provider_failure']=self::providerFailure($r);self::saveState($s);
                    }
                    throw new RuntimeException('Provider');
                }
                $captured=time();
                $s=self::advanceAttempt($s,'projection-unconfirmed',$lock);
                $last=$part===2?end($s['split_stage']['ids']):($s['ids']?end($s['ids']):null);
                $page=self::project($r['objects'],$last);
                if ($part!==0&&count($page['ids'])!==self::HALF) throw new RuntimeException('Incomplete split');
                if ($part===1) {
                    // Validate before staging; no archive write or progress increment.
                    self::decodeRows($page['rows'],$captured);
                    if ((string)$wpdb->get_var($wpdb->prepare('SELECT IS_USED_LOCK(%s)=CONNECTION_ID()',$lock))!=='1'||self::state()!==$s) throw new RuntimeException('Lost checkpoint');
                    $s['split_stage']=['grant'=>hash('sha256',serialize(BAKATA_DROPI_CATALOG_SPLIT_RECOVERY)),'captured_at'=>$captured,'ids'=>$page['ids'],'rows'=>$page['rows']];
                    $s['attempt_phase']='split-first-confirmed';$s['at']=time();self::saveState($s);$out=self::publicState($s);
                } else {
                    $s=self::advanceAttempt($s,'archive-unconfirmed',$lock);
                    if ($page['rows']) {
                        $decoded=self::decodeRows($page['rows'],$captured);
                        if ($part===2) {
                            $h=$s['split_stage'];
                            $decoded=array_merge(self::decodeRows($h['rows'],$h['captured_at']),$decoded);
                            $page['ids']=array_merge($h['ids'],$page['ids']);
                        }
                        $c='Bakata\\Core\\Intelligence\\VisibleCatalogPanel';
                        $saved=$c::persist($decoded,get_current_user_id());
                        if (($saved['inserted']??0)+($saved['replayed']??0)!==count($page['ids'])) throw new RuntimeException('Persistence');
                    }
                    $s=self::advanceAttempt($s,'checkpoint-unconfirmed',$lock);
                    $s['ids']=array_merge($s['ids'],$page['ids']);++$s['pages'];$s['at']=time();
                    unset($s['attempt_phase'],$s['split_stage']);
                    $s['state']=$s['pages']>=($s['target_pages']??self::INITIAL_PAGES)||count($page['ids'])<self::PAGE_SIZE?'done':'ready';
                    self::saveState($s);$out=self::publicState($s);
                }
            }
        } catch (Throwable $e) { $error=true; }
        finally { $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$lock)); }
        if ($error) wp_send_json_error(['message'=>'Captura detenida. Consulta el estado; no reintentar automáticamente.'],409);
        wp_send_json_success($out);
    }
    public static function footer(): void {
        if (!self::allowed()||($_GET['page']??null)!=='dropi-products') return;
        $config=wp_json_encode(['url'=>admin_url('admin-ajax.php'),'nonce'=>wp_create_nonce(self::ACTION),'action'=>self::ACTION],JSON_HEX_TAG|JSON_HEX_AMP|JSON_HEX_APOS|JSON_HEX_QUOT);
        echo '<script>window.bakataSessionCatalogPilot='.$config.';</script>';
        ?>
<style>
#bk-session-catalog-pilot{--bk-accent:#956642;--bk-line:#ded5cb;--bk-muted:#62564c;max-width:860px;margin:16px 0;padding:18px;background:#faf7f3;border:1px solid var(--bk-line);border-radius:14px;color:#30261f;box-sizing:border-box}
#bk-session-catalog-pilot *{box-sizing:border-box}
#bk-session-catalog-pilot .bk-head,#bk-session-catalog-pilot .bk-between{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}
#bk-session-catalog-pilot h2{margin:0;font-size:19px;color:#30261f}
#bk-session-catalog-pilot .bk-sub,#bk-session-catalog-pilot small{color:var(--bk-muted);font-size:12px}
#bk-session-catalog-pilot .bk-state{display:inline-flex;align-items:center;gap:7px;border:1px solid var(--bk-line);padding:5px 10px;border-radius:20px;font-weight:600;background:#fff}
#bk-session-catalog-pilot .bk-dot{width:9px;height:9px;border-radius:50%;background:#807269}
#bk-session-catalog-pilot[data-state="running"] .bk-dot{background:#208354;animation:bk-catalog-pulse 1.8s infinite}
#bk-session-catalog-pilot[data-state="reserved"] .bk-dot,#bk-session-catalog-pilot[data-state="error"] .bk-dot{background:#b35324}
#bk-session-catalog-pilot[data-state="paused"] .bk-dot{background:#a66f11}
#bk-session-catalog-pilot[data-state="done"] .bk-dot{background:#208354}
#bk-session-catalog-pilot .bk-fields,#bk-session-catalog-pilot .bk-stats{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:14px 0}
#bk-session-catalog-pilot label{display:block;font-weight:600;margin:0 0 5px}
#bk-session-catalog-pilot input{width:100%;min-height:38px;background:#fff;border:1px solid #bcb0a4;border-radius:7px;padding:4px 10px;color:#30261f}
#bk-session-catalog-pilot input[readonly]{background:#f1ebe5}
#bk-session-catalog-pilot .bk-actions{display:flex;gap:8px;flex-wrap:wrap;margin:14px 0}
#bk-session-catalog-pilot .button{border-radius:7px;min-height:36px;transition:transform .15s ease,box-shadow .15s ease}
#bk-session-catalog-pilot .button-primary{background:var(--bk-accent);border-color:var(--bk-accent);color:#fff}
#bk-session-catalog-pilot .button:not(:disabled):hover{transform:translateY(-1px);box-shadow:0 2px 5px #0002}
#bk-session-catalog-pilot .button:not(:disabled):active{transform:scale(.98)}
#bk-session-catalog-pilot .bk-progress,#bk-session-catalog-pilot .bk-stat{background:#fff;border:1px solid var(--bk-line);border-radius:10px;padding:12px}
#bk-session-catalog-pilot .bk-track{height:12px;border-radius:12px;background:#eee4da;overflow:hidden;margin:10px 0}
#bk-session-catalog-pilot .bk-bar{width:0;height:100%;border-radius:12px;background:linear-gradient(90deg,#946442,#b78c67);transition:width .5s ease;position:relative;overflow:hidden}
#bk-session-catalog-pilot[data-state="running"] .bk-bar:after{content:"";position:absolute;inset:0;background:repeating-linear-gradient(125deg,transparent 0 12px,#ffffff45 12px 20px);background-size:48px 48px;animation:bk-catalog-flow 1.6s linear infinite}
#bk-session-catalog-pilot .bk-number{display:block;font-size:24px;font-weight:700;line-height:1.3;font-variant-numeric:tabular-nums;color:#30261f}
#bk-session-catalog-pilot .bk-percent{font-size:24px;font-weight:700;color:#805333;font-variant-numeric:tabular-nums}
#bk-session-catalog-pilot .bk-message{margin:0;min-height:20px;color:#62564c}
#bk-session-catalog-pilot .bk-message[data-severity="warning"]{color:#a66f11}
#bk-session-catalog-pilot .bk-message[data-severity="error"]{color:#b35324;font-weight:600}
#bk-session-catalog-pilot .bk-message[data-severity="success"]{color:#208354}
#bk-session-catalog-pilot .bk-spinner{width:14px;height:14px;border:2px solid var(--bk-line);border-top-color:var(--bk-accent);border-radius:50%;display:none;vertical-align:middle;margin-right:7px}
#bk-session-catalog-pilot[data-state="running"] .bk-spinner{display:inline-block;animation:bk-catalog-spin .8s linear infinite}
#bk-session-catalog-pilot .bk-note{font-size:12px;color:var(--bk-muted);margin:7px 0 0}
@keyframes bk-catalog-pulse{50%{box-shadow:0 0 0 5px #20835425}}
@keyframes bk-catalog-flow{to{background-position:48px 0}}
@keyframes bk-catalog-spin{to{transform:rotate(360deg)}}
@media(max-width:480px){#bk-session-catalog-pilot{padding:12px}#bk-session-catalog-pilot .bk-fields,#bk-session-catalog-pilot .bk-stats{grid-template-columns:1fr}}
@media(prefers-reduced-motion:reduce){#bk-session-catalog-pilot *{animation:none!important;transition:none!important}}
</style>
<script>
(() => {
  'use strict';
  const cfg=window.bakataSessionCatalogPilot;
  const root=document.querySelector('.wrap');
  if(!cfg||!root||document.getElementById('bk-session-catalog-pilot'))return;
  const url=new URL(cfg.url,location.href);if(url.origin!==location.origin)return;
  const div=document.createElement('section');div.id='bk-session-catalog-pilot';div.dataset.state='loading';
  div.innerHTML='<div class="bk-head"><div><h2>Lectura del catálogo Dropi</h2><span class="bk-sub">BAKATÁ · Tienda 2</span></div><span class="bk-state"><span class="bk-dot" aria-hidden="true"></span><span data-bk="state">Consultando</span></span></div>'+
    '<div class="bk-fields"><div><label for="bk-catalog-from">Desde página</label><input id="bk-catalog-from" type="number" min="1" step="1" disabled></div><div><label for="bk-catalog-to">Hasta página</label><input id="bk-catalog-to" type="number" min="1" step="1" disabled></div></div>'+
    '<p class="bk-note">Selecciona el rango autorizado. Las páginas pendientes no se cuentan como procesadas.</p>'+
    '<div class="bk-actions"><button type="button" class="button button-primary" data-bk="start" disabled>Iniciar lectura</button><button type="button" class="button" data-bk="pause" disabled>Pausar</button><button type="button" class="button" data-bk="resume" disabled>Continuar</button><button type="button" class="button" data-bk="complete" disabled hidden>Completar página</button><button type="button" class="button" data-bk="retry-blocked" disabled hidden>Reintentar página</button><button type="button" class="button" data-bk="recover" disabled hidden>Recuperar página</button><button type="button" class="button" data-bk="refresh" disabled>Actualizar estado</button></div>'+
    '<div class="bk-progress"><div class="bk-between"><div><strong>Progreso de lectura</strong><br><small data-bk="range">Sin datos</small></div><span class="bk-percent" data-bk="percent">—</span></div><div class="bk-track" data-bk="track" role="progressbar" aria-label="Progreso de lectura" aria-valuemin="0" aria-valuemax="100"><div class="bk-bar" data-bk="bar"></div></div><div class="bk-between"><span data-bk="pages">—</span><small data-bk="remaining">—</small></div></div>'+
    '<div class="bk-stats"><div class="bk-stat"><small>Productos únicos del lector</small><strong class="bk-number" data-bk="unique">—</strong></div><div class="bk-stat"><small>Última página procesada</small><strong class="bk-number" data-bk="last">—</strong></div></div>'+
    '<p class="bk-note" data-bk="staged" aria-live="polite">Captura parcial: sin confirmar.</p>'+
    '<p class="bk-note" data-bk="gaps"></p><p class="bk-message" role="status" aria-live="polite"><span class="bk-spinner" aria-hidden="true"></span><span data-bk="message">Consultando checkpoint local…</span></p><p class="bk-note">Conserva esta pestaña abierta durante la lectura. No importa productos ni certifica cobertura del proveedor.</p>';
  const header=root.querySelector('h1');if(header)header.after(div);else root.prepend(div);
  const el=k=>div.querySelector('[data-bk="'+k+'"]'), from=div.querySelector('#bk-catalog-from'), to=div.querySelector('#bk-catalog-to');
  const fmt=n=>n.toLocaleString('es-CO');let s=null,busy=false,running=false,stop=false,uncertain=false,wake=null;
  const msg=(t,severity='info')=>{el('message').textContent=t;const box=el('message').closest('.bk-message');box.dataset.severity=severity;box.setAttribute('role',severity==='error'?'alert':'status');box.setAttribute('aria-live',severity==='error'?'assertive':'polite');};
  const providerSeverity=code=>/^http-4[0-9]{2}$/.test(code)?'warning':'error';
  const call=async(op,extra={})=>{
    const response=await fetch(url.href,{method:'POST',credentials:'same-origin',redirect:'error',body:new URLSearchParams({action:cfg.action,nonce:cfg.nonce,op,...extra})});
    const result=await response.json();if(!response.ok||result.success!==true)throw Error('Operación no confirmada.');
    const d=result.data;
    if(!d||!['new','ready','reserved','done'].includes(d.state)||!Number.isInteger(d.pages)||d.pages<0||!Number.isInteger(d.target_pages)||d.target_pages<1||!Number.isInteger(d.unique)||!Number.isInteger(d.next_page)||!Number.isInteger(d.max_end)||typeof d.can_start!=='boolean'||typeof d.can_resume!=='boolean'||typeof d.can_step!=='boolean'||typeof d.can_recover!=='boolean'||(d.can_recover&&(d.state!=='reserved'||d.range_end!==null))||typeof d.can_complete!=='boolean'||(d.complete_page!==null&&(!Number.isInteger(d.complete_page)||d.complete_page<1||d.complete_page>1000))||(d.complete_phase!==null&&!['provider-unconfirmed','projection-unconfirmed','archive-unconfirmed','checkpoint-unconfirmed'].includes(d.complete_phase))||(d.can_complete&&(d.state==='reserved'||d.complete_page===null))||typeof d.can_retry_blocked!=='boolean'||(d.retry_blocked_page!==null&&(!Number.isInteger(d.retry_blocked_page)||d.retry_blocked_page<1||d.retry_blocked_page>1000))||(d.retry_page!==null&&(!Number.isInteger(d.retry_page)||d.retry_page<1||d.retry_page>1000))||d.retry_page!==d.retry_blocked_page||(d.retry_phase!==null&&!['provider-unconfirmed','projection-unconfirmed','archive-unconfirmed','checkpoint-unconfirmed'].includes(d.retry_phase))||(d.can_retry_blocked&&(d.state==='reserved'||d.retry_blocked_page===null))||![0,1,2].includes(d.recovery_part)||![0,5].includes(d.staged_count)||(d.provider_failure!==null&&(typeof d.provider_failure!=='string'||!/^(transport|integration|invalid-response|unclassified|http-[1-5][0-9]{2})$/.test(d.provider_failure))))throw Error('Estado incompatible.');
    const hasRange=d.range_start!==null||d.range_end!==null;
    if(d.state==='reserved'?!['legacy-unknown','provider-unconfirmed','projection-unconfirmed','archive-unconfirmed','checkpoint-unconfirmed','split-first-confirmed'].includes(d.attempt_phase):d.attempt_phase!==null)throw Error('Etapa de intento incompatible.');
    if(d.pages>d.target_pages||d.target_pages>1000||d.unique<0||d.unique>10000||(!d.free_range&&(d.unique>d.pages*10||d.next_page!==d.pages+1))
      ||d.max_end<1||d.max_end>1000||typeof d.paused!=='boolean'||!Number.isInteger(d.wait)||d.wait<0||d.wait>10
      ||(hasRange&&(!Number.isInteger(d.range_start)||!Number.isInteger(d.range_end)||d.range_start<1||d.range_start>d.range_end||d.range_end>d.target_pages||(!d.free_range&&(d.pages<d.range_start-1||d.pages>d.range_end))||(d.free_range&&(d.next_page<d.range_start||d.next_page>d.range_end+1))))
      ||(d.can_step&&(!hasRange||d.state!=='ready'||d.paused||(d.free_range?d.next_page>d.range_end:d.pages>=d.range_end))))throw Error('Checkpoint incompatible.');
    if(typeof d.free_range!=='boolean'||typeof d.editable_range!=='boolean'||!Array.isArray(d.blocked_pages)||d.blocked_pages.some(x=>!Number.isInteger(x)||x<1||x>1000)||!Number.isInteger(d.last_page)||!Number.isInteger(d.range_done)||!Number.isInteger(d.suggested_from))throw Error('Rango incompatible.');
    return d;
  };
  const controls=()=>{
    const available=!!s&&!uncertain&&!busy;
    el('start').disabled=!(available&&s.can_start);
    el('resume').disabled=!(available&&s.can_resume);
    el('pause').disabled=stop||uncertain||!(running||(available&&s.can_resume&&!s.paused));
    el('complete').hidden=!s?.can_complete;el('complete').disabled=!(available&&s.can_complete);
    el('complete').textContent='Completar página '+(s?.complete_page??'');
    el('retry-blocked').hidden=!s?.can_retry_blocked;el('retry-blocked').disabled=!(available&&s.can_retry_blocked);
    el('retry-blocked').textContent='Reintentar página '+(s?.retry_blocked_page??'');
    el('recover').hidden=!s?.can_recover;el('recover').disabled=!(available&&s.can_recover);
    el('recover').textContent=s?.recovery_part?'Recuperar parte '+s.recovery_part+' de 2':'Recuperar página';
    el('refresh').disabled=busy;
    from.disabled=!(available&&s.can_start&&s.editable_range);
    from.readOnly=!s?.editable_range;
    to.disabled=!(available&&s.can_start);
  };
  const render=d=>{
    const old=s;s=d;
    const first=d.range_start??1,end=d.range_end??d.target_pages,total=end-first+1;
    const done=Math.min(total,Math.max(0,d.range_done)),pct=100*done/total;
    el('range').textContent=d.range_start===null?'Piloto acumulado':'Rango '+fmt(first)+'–'+fmt(end);
    el('percent').textContent=pct.toLocaleString('es-CO',{maximumFractionDigits:1})+'%';
    el('bar').style.width=pct+'%';el('track').setAttribute('aria-valuenow',String(pct));
    el('pages').textContent=fmt(done)+' de '+fmt(total)+' páginas';el('remaining').textContent=fmt(total-done)+' pendientes del rango';
    el('unique').textContent=fmt(d.unique);el('last').textContent=fmt(d.last_page);
    el('staged').textContent='Captura parcial: '+fmt(d.staged_count)+' productos preparados sin confirmar. No incluidos en el avance de páginas.';
    el('gaps').textContent='Cobertura: '+fmt(d.pages)+' de '+fmt(d.target_pages)+' páginas. '+(d.blocked_pages.length?'Pendientes de revisión: '+d.blocked_pages.map(fmt).join(', ')+'. ':'')+'No incluye capturas manuales externas al lector.';
    const firstInput=d.can_start?(d.editable_range?d.suggested_from:d.next_page):(d.range_start??d.next_page);
    from.min='1';from.max=String(d.max_end);to.max=String(d.max_end);
    if(!d.can_start||!old||old.next_page!==d.next_page||old.editable_range!==d.editable_range)from.value=String(firstInput);
    to.min=String(d.editable_range?1:firstInput);
    if(!d.can_start||!old||old.next_page!==d.next_page||Number(to.value)<Number(from.value)||Number(to.value)>d.max_end)to.value=String(d.can_start?d.max_end:(d.range_end??d.max_end));
    let state='ready',label='Listo';
    if(d.state==='reserved'){state='reserved';label='Revisión pendiente';}
    else if(running){state='running';label=stop?'Pausando':'En ejecución';}
    else if(d.paused){state='paused';label='Pausado';}
    else if(d.state==='done'||(d.range_end!==null&&!d.free_range&&d.pages===d.range_end)){state='done';label=done<total?'Fin observado':'Rango completado';}
    else if(d.can_resume){state='paused';label='Continuación disponible';}
    else if(d.state==='new'){state='ready';label='Sin iniciar';}
    div.dataset.state=state;el('state').textContent=label;controls();
  };
  const explain=()=>{
    if(s.can_complete){
      msg('Página '+fmt(s.complete_page)+' con captura parcial preparada. Completar incorpora la segunda mitad verificada (lectura única o archivo archivado, según la autorización del servidor) y cierra la página de forma atómica.',s.complete_phase==='provider-unconfirmed'?'warning':'info');
    }
    else if(s.can_retry_blocked){
      msg('Página '+fmt(s.retry_blocked_page)+' bloqueada pendiente de reintento. Reintentar lee una sola vez la página completa y cierra la página de forma atómica.',s.retry_phase==='provider-unconfirmed'?'warning':'info');
    }
    else if(s.state==='reserved'){
      const detail=({'legacy-unknown':'Etapa del intento anterior no registrada.','provider-unconfirmed':'Respuesta del proveedor no confirmada.','projection-unconfirmed':'Validación de los productos no confirmada.','archive-unconfirmed':'Persistencia de la página no confirmada.','checkpoint-unconfirmed':'Archivo procesado; avance del checkpoint no confirmado.','split-first-confirmed':'Primera mitad validada y preparada, sin avanzar el checkpoint.'})[s.attempt_phase]||'Etapa del intento no disponible.';
      const diagnostic=s.provider_failure?' Código: '+s.provider_failure+'.':'';
      const next=s.attempt_phase==='split-first-confirmed'&&!s.can_recover?' Espera el intervalo y pulsa Actualizar estado.':s.can_recover?' Recuperación manual autorizada para una consulta.':' No se puede reintentar automáticamente.';
      msg('Página '+fmt(s.next_page)+' pendiente de conciliación. '+detail+diagnostic+next+(s.editable_range?' Puedes seleccionar otro rango que excluya esta página.':''),s.provider_failure?providerSeverity(s.provider_failure):'warning');
    }
    else if(s.authorization_required)msg('Ampliación o continuación pendiente de autorización.');
    else if(s.paused)msg('Lectura pausada. Checkpoint conservado.');
    else if(s.state==='done')msg(s.free_range?'Rango finalizado. Puedes seleccionar otro rango; revisa la cobertura acumulada.':'Lectura finalizada dentro del alcance autorizado.',s.blocked_pages.length?'warning':'success');
    else if(!s.free_range&&s.range_end!==null&&s.pages===s.range_end)msg('Rango completado. Selecciona el siguiente bloque consecutivo.',s.blocked_pages.length?'warning':'success');
    else msg('Checkpoint local consultado. Siguiente página: '+fmt(s.next_page)+'.');
  };
  const failure=()=>{uncertain=true;el('staged').textContent='Captura parcial: sin confirmar.';div.dataset.state='error';el('state').textContent='Estado sin confirmar';msg('Operación no confirmada. Actualiza el estado; no se reintenta automáticamente.','error');controls();};
  const refresh=async()=>{if(busy)return;busy=true;controls();try{const d=await call('status');uncertain=false;render(d);explain();}catch(_){failure();}finally{busy=false;controls();}};
  const sleep=ms=>new Promise(resolve=>{const timer=setTimeout(()=>{wake=null;resolve();},ms);wake=()=>{clearTimeout(timer);wake=null;resolve();};});
  const binding=()=>({from_page:String(s.range_start),to_page:String(s.range_end)});
  const run=async(op,extra={})=>{
    if(busy||uncertain)return;
    busy=true;stop=false;running=true;controls();
    try{
      render(await call(op,extra));
      while(!stop&&s.can_step){
        if(s.wait>0){msg('Esperando intervalo autorizado antes de la página '+fmt(s.next_page)+'…');await sleep(s.wait*1000+250);}
        if(stop)break;
        msg('Leyendo página '+fmt(s.next_page)+'…');render(await call('step',{...binding(),expected_page:String(s.next_page)}));
      }
      if(stop&&s.can_resume&&!s.paused)render(await call('pause',binding()));
      running=false;render(s);explain();
    }catch(_){running=false;failure();}
    finally{busy=false;stop=false;controls();}
  };
  el('start').onclick=()=>{
    const a=Number(from.value),b=Number(to.value);
    if(!s||!s.can_start||!Number.isInteger(a)||!Number.isInteger(b)||a<1||(!s.editable_range&&a!==s.next_page)||b<a||b>s.max_end||s.blocked_pages.some(p=>p>=a&&p<=b)){msg('Selecciona un rango válido que excluya páginas pendientes de revisión.');return;}
    run('start',{from_page:String(a),to_page:String(b)});
  };
  el('resume').onclick=()=>{if(s?.can_resume)run('resume',binding());};
  el('pause').onclick=async()=>{
    if(running){stop=true;controls();el('state').textContent='Pausando';msg('Pausa solicitada; se conserva la última página confirmada.');if(wake)wake();return;}
    if(busy||uncertain||!s?.can_resume)return;
    busy=true;controls();try{render(await call('pause',binding()));explain();}catch(_){failure();}finally{busy=false;controls();}
  };
  el('complete').onclick=async()=>{
    if(busy||uncertain||!s?.can_complete)return;
    if(!window.confirm('Completar la página '+fmt(s.complete_page)+': se conservan las cinco filas preparadas y se incorpora la segunda mitad verificada una sola vez, sin releer las preparadas. ¿Continuar?'))return;
    busy=true;controls();
    try{render(await call('recover',{expected_page:String(s.complete_page),confirm:'deferred-'+s.complete_page}));explain();}
    catch(_){failure();}finally{busy=false;controls();}
  };
  el('retry-blocked').onclick=async()=>{
    if(busy||uncertain||!s?.can_retry_blocked)return;
    if(!window.confirm('Reintentar la página '+fmt(s.retry_blocked_page)+': se lee la página completa una sola vez y se cierra de forma atómica si la respuesta es exactamente válida. ¿Continuar?'))return;
    busy=true;controls();
    try{render(await call('retry-blocked',{expected_page:String(s.retry_blocked_page),confirm:'retry-blocked-'+s.retry_blocked_page}));explain();}
    catch(_){failure();}finally{busy=false;controls();}
  };
  el('recover').onclick=async()=>{
    if(busy||uncertain||!s?.can_recover)return;
    const part=s.recovery_part;
    if(!window.confirm((part?'Leer cinco productos, parte '+part+' de la página ':'Repetir solo la página ')+fmt(s.next_page)+' (la consulta anterior pudo llegar a Dropi). ¿Continuar?'))return;
    busy=true;controls();
    try{render(await call('recover',{expected_page:String(s.next_page),confirm:part?'split-'+part:'repeat-once'}));explain();}
    catch(_){failure();}finally{busy=false;controls();}
  };
  el('refresh').onclick=refresh;
  refresh();
})();
</script>
        <?php
    }
}
