<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Admin-initiated observations of the rendered Dropify table, not supplier quotes. */
final class VisibleCatalogPanel
{
    public const SLUG='bakata-visible-catalog';
    public const CAPTURE_SLUG='bakata-catalog-capture';
    public const STATUS_OPTION='bakata_catalog_capture_status_v1';
    public const CANCEL_OPTION='bakata_catalog_census_cancel_v1';
    public const STATUS_SCHEMA='bakata-catalog-capture-status-v1';
    private const STATUS_MAX_BYTES=32768;
    private const CATALOG_REFERENCE=9999;
    private const ACTION='bakata_visible_catalog_save';
    private const MAX_ROWS=100000;
    // Hard latest-identities ceiling already enforced fail-closed by
    // VisibleCatalogQuality::LIMIT and VisibleCatalogExport::LIMIT (10000).
    private const MAX_LATEST=10000;
    private const FIELDS=['external_id','sku','title','display_price','suggested_price','display_stock','category','warehouse','store'];
    private const V2_FIELDS=['external_id','sku','title','display_price','suggested_price','display_stock','category','warehouse','store','supplier_store_id'];
    public static function register(): void
    {
        add_action('admin_menu',[self::class,'menu'],20);
        add_action('wp_ajax_'.self::ACTION,[self::class,'save']);
        add_action('admin_post_bakata_catalog_census_request',[self::class,'submitCensusRequest']);
        add_action('admin_post_bakata_visible_catalog_export',[self::class,'exportLatest']);
    }
    public static function menu(): void
    {
        add_submenu_page(AdminPanel::SLUG,'Catálogo Dropi','Catálogo Dropi',AdminPanel::CAPABILITY,self::SLUG,[self::class,'render']);
        add_submenu_page(AdminPanel::SLUG,'Captura de productos','Captura de productos',AdminPanel::CAPABILITY,self::CAPTURE_SLUG,[self::class,'renderCapture']);
    }
    private static function amount(string $v,int $max): ?int
    {
        if (in_array($v,['','—','-'],true)) return null;
        if (!preg_match('/\A(?:0|[1-9][0-9]{0,11}|[1-9][0-9]{0,2}(?:\.[0-9]{3}){1,3})\z/D',$v)) throw new \InvalidArgumentException('Number');
        $n=(int)str_replace('.','',$v);
        if ($n>$max) throw new \InvalidArgumentException('Number');
        return $n;
    }
    public static function decode(string $raw,int $now): array
    {
        if ($raw==='' || strlen($raw)>262144) throw new \InvalidArgumentException('Size');
        $data=json_decode($raw,true,12,JSON_THROW_ON_ERROR);
        $schema=is_array($data)?($data['schema']??null):null;
        $v2=$schema==='bakata-dropify-visible-v2';
        if (!is_array($data) || count($data)!==3
            || !in_array($schema,['bakata-dropify-visible-v1','bakata-dropify-visible-v2'],true)
            || !is_string($data['captured_at']??null) || !is_array($data['rows']??null)
            || !array_is_list($data['rows']) || count($data['rows'])<1 || count($data['rows'])>100) throw new \InvalidArgumentException('Schema');
        $fields=$v2?self::V2_FIELDS:self::FIELDS;
        $at=$data['captured_at'];
        if (!preg_match('/\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z\z/D',$at)) throw new \InvalidArgumentException('Time');
        $dt=\DateTimeImmutable::createFromFormat('!Y-m-d\TH:i:s.v\Z',$at,new \DateTimeZone('UTC'));
        if (!$dt || $dt->format('Y-m-d\TH:i:s.v\Z')!==$at || $dt->getTimestamp()>$now+300) throw new \InvalidArgumentException('Time');
        $seen=[];$out=[];
        foreach ($data['rows'] as $item) {
            if (!is_array($item) || count($item)!==count($fields)) throw new \InvalidArgumentException('Fields');
            $row=[];
            foreach ($fields as $f) {
                $v=$item[$f]??null;
                if (!is_string($v) || strlen($v)>2048 || preg_match('/[\x00-\x1f\x7f]/u',$v)!==0 || preg_match('/\A.{0,512}\z/usD',$v)!==1) throw new \InvalidArgumentException('Field');
                $row[$f]=$v;
            }
            if (!preg_match('/\A[1-9][0-9]{0,29}\z/D',$row['external_id']) || trim($row['title'])==='' || trim($row['store'])==='') throw new \InvalidArgumentException('Identity');
            if ($v2 && preg_match('/\A[1-9][0-9]{0,9}\z/D',$row['supplier_store_id'])!==1) throw new \InvalidArgumentException('Supplier store');
            $key=hash('sha256',json_encode([$row['store'],$row['external_id']],JSON_THROW_ON_ERROR));
            if (isset($seen[$key])) throw new \InvalidArgumentException('Duplicate');
            $seen[$key]=true;
            foreach (['display_price'=>10000000000,'suggested_price'=>10000000000,'display_stock'=>10000000] as $f=>$max) $row[$f]=self::amount($row[$f],$max);
            $payload=json_encode($row,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE);
            $out[]=['identity'=>$key,'observed_at'=>$at,'payload'=>$payload,'digest'=>hash('sha256',$payload)];
        }
        return $out;
    }
    private static function table(): string
    {
        global $wpdb;
        $name=$wpdb->prefix.'bakata_visible_catalog';
        if (!preg_match('/\A[A-Za-z0-9_]{1,64}\z/D',$name)) throw new \RuntimeException('Table');
        return $name;
    }
    private static function exists(string $table): bool
    {
        global $wpdb;
        return $wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s',$wpdb->esc_like($table)))===$table;
    }
    /**
     * Plane of one decoded/stored payload: 'v1' (session shape, nine fields),
     * 'v2' (host shape, ten fields with a pattern-valid supplier_store_id), or
     * null when provenance is indeterminate (shape, digest or identity incoherent).
     */
    private static function planeOfPayload(mixed $payload,mixed $digest,mixed $identity): ?string
    {
        if (!is_string($payload)||!is_string($digest)||!is_string($identity)) return null;
        if (!hash_equals(hash('sha256',$payload),$digest)) return null;
        try {$data=json_decode($payload,true,12,JSON_THROW_ON_ERROR);}catch (\JsonException) {return null;}
        if (!is_array($data)) return null;
        $keys=array_keys($data);sort($keys);
        $v1=self::FIELDS;$v2=self::V2_FIELDS;sort($v1);sort($v2);
        $externalId=$data['external_id']??null;$store=$data['store']??null;
        if (!is_string($externalId)||preg_match('/\A[1-9][0-9]{0,29}\z/D',$externalId)!==1
            ||!is_string($store)||trim($store)==='') return null;
        if (!hash_equals(hash('sha256',json_encode([$store,$externalId],JSON_THROW_ON_ERROR)),$identity)) return null;
        if ($keys===$v1) return 'v1';
        if ($keys===$v2) return is_string($data['supplier_store_id']??null)&&preg_match('/\A[1-9][0-9]{0,9}\z/D',$data['supplier_store_id'])===1?'v2':null;
        return null;
    }
    /** Pattern-valid supplier_store_id of a v2 payload, or null when undeterminable. */
    private static function supplierOfPayload(mixed $payload): ?string
    {
        if (!is_string($payload)) return null;
        try {$data=json_decode($payload,true,12,JSON_THROW_ON_ERROR);}catch (\JsonException) {return null;}
        if (!is_array($data)) return null;
        $supplier=$data['supplier_store_id']??null;
        return is_string($supplier)&&preg_match('/\A[1-9][0-9]{0,9}\z/D',$supplier)===1?$supplier:null;
    }
    public static function persist(array $rows,int $operator): array
    {
        global $wpdb;
        $table=self::table();
        $lock='bk_visible_'.substr(hash('sha256',DB_NAME.':'.$table),0,48);
        $prior=$wpdb->suppress_errors(true);
        $locked=false;$tx=false;
        try {
            if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,3)',$lock))!=='1') throw new \RuntimeException('Busy');
            $locked=true;
            if (!self::exists($table)) {
                $sql="CREATE TABLE IF NOT EXISTS `$table` (identity CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL, observed_at CHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL, digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL, payload LONGTEXT NOT NULL, operator_id BIGINT UNSIGNED NOT NULL, PRIMARY KEY(identity,observed_at), KEY observed_at(observed_at)) ENGINE=InnoDB ".$wpdb->get_charset_collate();
                if ($wpdb->query($sql)===false) throw new \RuntimeException('Schema');
            }
            $status=$wpdb->get_row($wpdb->prepare('SHOW TABLE STATUS WHERE Name=%s',$table),ARRAY_A);
            if (!is_array($status) || strcasecmp((string)($status['Engine']??''),'InnoDB')!==0) throw new \RuntimeException('Engine');
            if ($wpdb->query('START TRANSACTION')===false) throw new \RuntimeException('Transaction');
            $tx=true;
            $count=$wpdb->get_var("SELECT COUNT(*) FROM `$table`");
            if ($count===null) throw new \RuntimeException('Count');
            // D9 barrier (P4) + latest capacity gate (P5), inside the GET_LOCK
            // and transaction above; nothing is compared outside this lock.
            // Reject the whole batch (rollback in finally, zero inserts) when
            // provenance is indeterminate, the batch mixes planes, or any
            // existing row for a batch identity is of the other/indeterminate
            // plane (hence a latest of the other plane always rejects).
            // Invariant: every identity keeps all its rows in one plane (v1 or
            // v2) and, when v2, a single supplier_store_id fixed by its first
            // write; a batch mixing planes or suppliers on an identity rejects.
            // P5: COUNT(DISTINCT identity) is the current latest count; the
            // table is append-only so host sweep removals never free quota.
            // Only growth beyond MAX_LATEST rejects: replay/update of existing
            // identities contributes zero new latest and never counts double.
            if ($rows!==[]) {
                $batchPlane=null;$batchIdentities=[];$batchSupplier=[];
                foreach ($rows as $r) {
                    $plane=is_array($r)?self::planeOfPayload($r['payload']??null,$r['digest']??null,$r['identity']??null):null;
                    if ($plane===null) throw new \InvalidArgumentException('D9-PLANE-MIX');
                    if ($batchPlane===null) $batchPlane=$plane;
                    elseif ($plane!==$batchPlane) throw new \InvalidArgumentException('D9-PLANE-MIX');
                    if ($plane==='v2') {
                        $supplier=is_array($r)?self::supplierOfPayload($r['payload']??null):null;
                        if ($supplier===null) throw new \InvalidArgumentException('D9-PLANE-MIX');
                        if (isset($batchSupplier[$r['identity']])&&$batchSupplier[$r['identity']]!==$supplier)
                            throw new \InvalidArgumentException('D9-PLANE-MIX');
                        $batchSupplier[$r['identity']]=$supplier;
                    }
                    $batchIdentities[$r['identity']]=true;
                }
                $latest=$wpdb->get_var("SELECT COUNT(DISTINCT identity) FROM `$table`");
                if ($latest===null||$wpdb->last_error!=='') throw new \RuntimeException('Count');
                $newIdentities=0;
                foreach (array_keys($batchIdentities) as $identity) {
                    $existing=$wpdb->get_results($wpdb->prepare("SELECT payload,digest FROM `$table` WHERE identity=%s",$identity),ARRAY_A);
                    if (!is_array($existing)||$wpdb->last_error!=='') throw new \RuntimeException('Read');
                    if ($existing===[]) {++$newIdentities;continue;}
                    foreach ($existing as $stored) {
                        $storedPlane=is_array($stored)?self::planeOfPayload($stored['payload']??null,$stored['digest']??null,$identity):null;
                        if ($storedPlane===null||$storedPlane!==$batchPlane) throw new \InvalidArgumentException('D9-PLANE-MIX');
                        if ($batchPlane==='v2') {
                            $storedSupplier=is_array($stored)?self::supplierOfPayload($stored['payload']??null):null;
                            if ($storedSupplier===null||$storedSupplier!==($batchSupplier[$identity]??null))
                                throw new \InvalidArgumentException('D9-PLANE-MIX');
                        }
                    }
                }
                if ($newIdentities>0&&(int)$latest+$newIdentities>self::MAX_LATEST)
                    throw new \InvalidArgumentException('CAPACITY-WP-LATEST');
            }
            $inserted=0;$replayed=0;
            foreach ($rows as $r) {
                $digest=$wpdb->get_var($wpdb->prepare("SELECT digest FROM `$table` WHERE identity=%s AND observed_at=%s",$r['identity'],$r['observed_at']));
                if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
                if ($digest!==null) {
                    if (!hash_equals((string)$digest,$r['digest'])) throw new \InvalidArgumentException('Conflict');
                    ++$replayed;continue;
                }
                if ((int)$count+$inserted>=self::MAX_ROWS) throw new \InvalidArgumentException('Capacity');
                if ($wpdb->insert($table,$r+['operator_id'=>$operator],['%s','%s','%s','%s','%d'])!==1) throw new \RuntimeException('Write');
                ++$inserted;
            }
            if ($wpdb->query('COMMIT')===false) throw new \RuntimeException('Commit');
            $tx=false;
            return ['inserted'=>$inserted,'replayed'=>$replayed];
        } finally {
            if ($tx) $wpdb->query('ROLLBACK');
            if ($locked) $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$lock));
            $wpdb->suppress_errors($prior);
        }
    }
    /**
     * Latest archived row for one exact pilot identity, revalidated fail-closed.
     * Returns the nine pilot fields as strings, or null when nothing is archived.
     * A digest mismatch or corrupted payload throws instead of returning a row.
     */
    public static function archivedCandidateRow(string $externalId): ?array
    {
        global $wpdb;
        if (!preg_match('/\A[1-9][0-9]{0,11}\z/D',$externalId)) throw new \InvalidArgumentException('Identity');
        $table=self::table();
        $identity=hash('sha256',json_encode(['bakata.store',$externalId],JSON_THROW_ON_ERROR));
        $found=$wpdb->get_row($wpdb->prepare("SELECT payload,digest FROM `$table` WHERE identity=%s ORDER BY observed_at DESC LIMIT 1",$identity),ARRAY_A);
        if ($found===null) return null;
        $payload=$found['payload']??null;$digest=$found['digest']??null;
        if (!is_string($payload)||!is_string($digest)||!hash_equals(hash('sha256',$payload),$digest)) throw new \RuntimeException('Archive digest');
        try {$data=json_decode($payload,true,12,JSON_THROW_ON_ERROR);}catch (\JsonException) {throw new \RuntimeException('Archive payload');}
        if (!is_array($data)||(string)($data['external_id']??'')!==$externalId) throw new \RuntimeException('Archive identity');
        // Rule A: an exact v1/v2 key set only. A media/v3 payload is rejected
        // instead of being silently projected through the nine-field path.
        $keys=array_keys($data);sort($keys);
        $v1=self::FIELDS;sort($v1);
        $v2=self::V2_FIELDS;sort($v2);
        if ($keys!==$v1&&$keys!==$v2) throw new \RuntimeException('Archive schema');
        if ($keys===$v2&&(!is_string($data['supplier_store_id'])
            ||preg_match('/\A[1-9][0-9]{0,9}\z/D',$data['supplier_store_id'])!==1))
            throw new \RuntimeException('Archive supplier');
        $amounts=['display_price'=>true,'suggested_price'=>true,'display_stock'=>true];
        $out=[];
        foreach (self::FIELDS as $field) {
            if (!array_key_exists($field,$data)) throw new \RuntimeException('Archive fields');
            $value=$data[$field];
            if ($field==='external_id') {$out[$field]=$externalId;continue;}
            if (isset($amounts[$field])) {
                if ($value===null) {$out[$field]='';continue;}
                if (is_int($value)) {$out[$field]=(string)$value;continue;}
                if (is_string($value)&&($value===''||preg_match('/\A[0-9]{1,12}\z/D',$value))) {$out[$field]=$value;continue;}
                throw new \RuntimeException('Archive amount');
            }
            if (!is_string($value)||strlen($value)>2048) throw new \RuntimeException('Archive field');
            $out[$field]=$value;
        }
        if ($out['store']!=='bakata.store') throw new \RuntimeException('Archive store');
        $check=hash('sha256',json_encode([$out['store'],$out['external_id']],JSON_THROW_ON_ERROR));
        if (!hash_equals($check,$identity)) throw new \RuntimeException('Archive identity');
        return $out;
    }
    public static function save(): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) wp_send_json_error([],403);
        if (($_SERVER['REQUEST_METHOD']??'')!=='POST') wp_send_json_error([],405);
        if (!check_ajax_referer(self::ACTION,'nonce',false)) wp_send_json_error([],403);
        $raw=$_POST['payload']??null;
        if (!is_string($raw) || strlen($raw)>524288) wp_send_json_error([],400);
        try {
            $rows=self::decode(wp_unslash($raw),time());
            $result=self::persist($rows,get_current_user_id());
        } catch (\InvalidArgumentException|\JsonException) { wp_send_json_error([],400); }
        catch (\Throwable) { wp_send_json_error([],503); }
        wp_send_json_success($result);
    }
    private static function param(string $key): string
    {
        return isset($_GET[$key]) && is_string($_GET[$key])?sanitize_text_field(wp_unslash($_GET[$key])):'';
    }
    private const SORTS=[
        'recent'=>'Más recientes','price_low'=>'Precio mostrado: menor a mayor','price_high'=>'Precio mostrado: mayor a menor',
        'spread'=>'Mayor diferencia de precios','stock'=>'Mayor stock','price_change'=>'Mayor cambio de precio','stock_change'=>'Mayor cambio de stock',
    ];
    public static function browse(array $filters,int $page=1): array
    {
        return self::query($filters,max(1,min(2000,$page)),50,null,false);
    }
    public static function browsePage(array $filters,int $page=1): array
    {
        global $wpdb;
        if (!self::exists(self::table())) {
            if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
            return ['total'=>0,'page'=>1,'pages'=>1,'rows'=>[]];
        }
        $size=50;
        $counts=self::query($filters,1,$size,null,true);
        if (!isset($counts[0]['total']) || !is_numeric($counts[0]['total'])) throw new \RuntimeException('Count');
        $total=(int)$counts[0]['total'];
        if ($total<0) throw new \RuntimeException('Count');
        $pages=max(1,(int)ceil($total/$size));
        $page=max(1,min($pages,$page));
        $result=['total'=>$total,'page'=>$page,'pages'=>$pages,
            'rows'=>array_slice(self::query($filters,$page,$size,null,false),0,$size)];
        // Double read (Rule A): one additional batched media query per page,
        // only when the local media mirror is explicitly enabled. The catalog
        // query and its payload are unchanged.
        require_once __DIR__.'/VisibleCatalogMedia.php';
        if (VisibleCatalogMedia::enabled()) $result['media']=VisibleCatalogMedia::readPage(array_column($result['rows'],'identity'),time());
        return $result;
    }
    private const OBSERVED_ELIGIBLE='(observed_at >= %s AND observed_at <= %s AND stock IS NOT NULL AND stock > 0 AND price IS NOT NULL)';
    private static function observationBounds(int $now): array
    {
        return [gmdate('Y-m-d\TH:i:s',$now-86400).'.000Z',gmdate('Y-m-d\TH:i:s',$now).'.999Z'];
    }

    /** Fixed reason predicates, shared by aggregate and drill-down. */
    private const RETENTION_REASONS=[
        'stale'=>'observed_at < %s','future'=>'observed_at > %s',
        'stock_zero'=>'stock = 0','stock_unknown'=>'(stock IS NULL OR stock < 0)',
        'price_missing'=>'price IS NULL',
    ];
    public static function retentionReason(mixed $value):string
    {
        return is_string($value)&&isset(self::RETENTION_REASONS[$value])?$value:'';
    }

    /** Per-request memo of read-only aggregates. Exceptions are replayed, not re-queried. */
    private static array $requestMemo=[];

    private static function memo(string $key,callable $work): mixed
    {
        if (array_key_exists($key,self::$requestMemo)) {
            $cached=self::$requestMemo[$key];
            if ($cached instanceof \Throwable) throw $cached;
            return $cached;
        }
        try { return self::$requestMemo[$key]=$work(); }
        catch (\Throwable $error) { self::$requestMemo[$key]=$error; throw $error; }
    }

    /** Test-only reset; a real request starts with an empty memo. */
    public static function resetRequestCache(): void
    {
        self::$requestMemo=[];
    }

    /** Owner-side summary of latest observations, independent of pagination and filters.
     * Internal application method; no public endpoint, external request or commercial write.
     * A missing ledger is unknown, not a verified zero. */
    public static function observedOverview(int $now): ?array
    {
        return self::memo('observedOverview:'.$now,static function() use ($now): ?array {
        global $wpdb;
        $prior=$wpdb->suppress_errors(true);
        try {
            $table=self::table();
            if (!self::exists($table)) {
                if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
                return null;
            }
            $ledgers=[];
            foreach (['requests'=>'bakata_observed_research','attempts'=>'bakata_research_attempt','manual'=>'bakata_observed_market'] as $key=>$suffix) {
                $name=$wpdb->prefix.$suffix;
                if (!preg_match('/\A[A-Za-z0-9_]{1,64}\z/D',$name)) throw new \RuntimeException('Table');
                $ledgers[$key]=self::exists($name)?$name:null;
                if ($wpdb->last_error!=='') $ledgers[$key]=null;
            }
            $research=$ledgers['requests']!==null && $ledgers['attempts']!==null && $ledgers['manual']!==null;
            $extra='';
            if ($research) {
                $r=$ledgers['requests'];$a=$ledgers['attempts'];$m=$ledgers['manual'];
                $binding="r.identity=v.identity AND r.observed_at=v.observed_at AND r.observation_digest=v.digest AND r.state='pending_integration'";
                $extra=",COALESCE(SUM(EXISTS(SELECT 1 FROM `$r` r WHERE $binding)),0) requested";
                foreach (['completed','reserved','uncertain'] as $state)
                    $extra.=",COALESCE(SUM(EXISTS(SELECT 1 FROM `$r` r JOIN `$a` a ON a.request_id=r.request_id WHERE $binding AND a.state='$state')),0) $state";
                $extra.=",COALESCE(SUM(EXISTS(SELECT 1 FROM `$m` m WHERE m.identity=v.identity AND m.observed_at=v.observed_at AND m.observation_digest=v.digest)),0) manual";
            }
            $eligible=self::OBSERVED_ELIGIBLE;
            $reasonSql=[];
            foreach (self::RETENTION_REASONS as $key=>$predicate) $reasonSql[]="COALESCE(SUM($predicate),0) $key";
            $reasonColumns=implode(',',$reasonSql);
            $sql="SET STATEMENT max_statement_time=1 FOR WITH latest AS (
                SELECT t.identity,t.observed_at,t.digest,t.payload FROM `$table` t
                JOIN (SELECT identity,MAX(observed_at) latest_at FROM `$table` GROUP BY identity) l
                ON l.identity=t.identity AND l.latest_at=t.observed_at
            ), vals AS (
                SELECT identity,observed_at,digest,
                    CAST(JSON_VALUE(payload,'$.display_stock') AS SIGNED) stock,
                    CAST(JSON_VALUE(payload,'$.display_price') AS SIGNED) price FROM latest
            ) SELECT COUNT(*) products,COALESCE(SUM(CASE WHEN $eligible THEN 1 ELSE 0 END),0) review,
                $reasonColumns $extra FROM vals v";
            $bounds=self::observationBounds($now);
            $row=$wpdb->get_row($wpdb->prepare($sql,...array_merge($bounds,$bounds)),ARRAY_A);
            if (!is_array($row) || $wpdb->last_error!=='') throw new \RuntimeException('Read');
            $counts=[];
            $fields=['products','review','stale','future','stock_zero','stock_unknown','price_missing'];
            if ($research) $fields=array_merge($fields,['requested','completed','reserved','uncertain','manual']);
            foreach ($fields as $key) {
                $value=$row[$key]??null;
                if (!is_scalar($value) || !preg_match('/\A[0-9]{1,10}\z/D',(string)$value)) throw new \RuntimeException('Count');
                $counts[$key]=(int)$value;
            }
            $total=$counts['products'];
            if ($total>self::MAX_ROWS || $counts['review']>$total) throw new \RuntimeException('Count');
            $retained=$total-$counts['review'];
            $reasons=array_intersect_key($counts,array_flip(['stale','future','stock_zero','stock_unknown','price_missing']));
            if (max($reasons)>$retained || array_sum($reasons)<$retained
                || $reasons['stale']+$reasons['future']>$retained || $reasons['stock_zero']+$reasons['stock_unknown']>$retained)
                throw new \RuntimeException('Retention');
            $states=$research?array_intersect_key($counts,array_flip(['requested','completed','reserved','uncertain','manual'])):null;
            if ($states!==null && (max($states)>$total || $states['completed']+$states['reserved']+$states['uncertain']>$states['requested']))
                $states=null;
            return ['basis'=>'latest-observation','captured_at'=>gmdate('Y-m-d\TH:i:s\Z',$now),
                'products'=>$total,'review'=>$counts['review'],'retained'=>$retained,'reasons'=>$reasons,'research'=>$states];
        } finally { $wpdb->suppress_errors($prior); }
        });
    }

    private static function query(array $filters,int $page,int $size,?int $now,bool $count): array
    {
        global $wpdb;
        $table=self::table();
        $where=[];$args=[];
        foreach (['bk_q','bk_category','bk_warehouse'] as $key) {
            $v=$filters[$key]??'';
            if (!is_string($v) || strlen($v)>480) throw new \InvalidArgumentException('Filter');
            if ($v==='') continue;
            if ($key==='bk_q') {
                $like='%'.$wpdb->esc_like($v).'%';
                $where[]="(title LIKE %s OR sku LIKE %s OR external_id LIKE %s)";
                array_push($args,$like,$like,$like);
            } else {
                $field=$key==='bk_category'?'category':'warehouse';
                $where[]="$field = %s";$args[]=$v;
            }
        }
        $stock=$filters['bk_stock']??'';
        if ($stock==='positive') $where[]='stock > 0';
        elseif ($stock==='zero') $where[]='stock = 0';
        elseif ($stock==='unknown') $where[]='stock IS NULL';
        // Match observedCandidate's second-resolution time and explicit null semantics.
        if ($now!==null) {
            $status=$filters['bk_status']??'';
            if (in_array($status,['review','blocked'],true)) {
                $eligible=self::OBSERVED_ELIGIBLE;
                $where[]=$status==='review'?$eligible:'NOT '.$eligible;
                array_push($args,...self::observationBounds($now));
            }
            $reason=self::retentionReason($filters['bk_reason']??null);
            if ($reason!=='') {
                $where[]=self::RETENTION_REASONS[$reason];
                if ($reason==='stale'||$reason==='future') $args[]=self::observationBounds($now)[$reason==='stale'?0:1];
            }
        }
        $sort=$filters['bk_sort']??'recent';
        $orders=[
            'recent'=>'observed_at DESC',
            'price_low'=>'price IS NULL, price ASC',
            'price_high'=>'price IS NULL, price DESC',
            'spread'=>'spread IS NULL, spread DESC',
            'stock'=>'stock IS NULL, stock DESC',
            'stock_low'=>'stock IS NULL, stock ASC',
            'price_change'=>'price_delta IS NULL, ABS(price_delta) DESC',
            'stock_change'=>'stock_delta IS NULL, ABS(stock_delta) DESC',
        ];
        $order=$orders[is_string($sort)?$sort:'']??$orders['recent'];
        // Only the latest observation is filtered. The previous one is used solely for deltas.
        $sql="WITH latest AS (
            SELECT t.identity,t.observed_at,t.payload,t.digest,
                (SELECT MAX(h.observed_at) FROM $table h WHERE h.identity=t.identity AND h.observed_at<t.observed_at) previous_at
            FROM $table t JOIN (SELECT identity,MAX(observed_at) latest_at FROM $table GROUP BY identity) l
                ON l.identity=t.identity AND l.latest_at=t.observed_at
        ), vals AS (
            SELECT l.identity,l.observed_at,l.payload,l.digest,l.previous_at,
                JSON_VALUE(l.payload,'$.title') title,JSON_VALUE(l.payload,'$.sku') sku,
                JSON_VALUE(l.payload,'$.external_id') external_id,JSON_VALUE(l.payload,'$.category') category,
                JSON_VALUE(l.payload,'$.warehouse') warehouse,
                CAST(JSON_VALUE(l.payload,'$.display_price') AS SIGNED) price,
                CAST(JSON_VALUE(l.payload,'$.suggested_price') AS SIGNED) suggested,
                CAST(JSON_VALUE(l.payload,'$.display_stock') AS SIGNED) stock,
                CAST(JSON_VALUE(p.payload,'$.display_price') AS SIGNED) previous_price,
                CAST(JSON_VALUE(p.payload,'$.display_stock') AS SIGNED) previous_stock
            FROM latest l LEFT JOIN $table p ON p.identity=l.identity AND p.observed_at=l.previous_at
        ), metrics AS (
            SELECT *,suggested-price spread,price-previous_price price_delta,stock-previous_stock stock_delta FROM vals
        ) SELECT ".($count?'COUNT(*) AS total':'*')." FROM metrics".($where?' WHERE '.implode(' AND ',$where):'');
        if (!$count) {
            $sql.=" ORDER BY $order,identity ASC LIMIT %d OFFSET %d";
            $args[]=$size+1;$args[]=($page-1)*$size;
        }
        $rows=$wpdb->get_results($args?$wpdb->prepare($sql,...$args):$sql,ARRAY_A);
        if (!is_array($rows) || $wpdb->last_error!=='') throw new \RuntimeException('Read');
        return $rows;
    }
    public static function observedSearch(array $filters,int $page,int $now): array
    {
        global $wpdb;
        if (!self::exists(self::table())) {
            if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
            return ['total'=>0,'page'=>1,'pages'=>1,'rows'=>[]];
        }
        $size=20;
        $counts=self::query($filters,1,$size,$now,true);
        if (!isset($counts[0]['total'])) throw new \RuntimeException('Count');
        $total=(int)$counts[0]['total'];
        $pages=max(1,(int)ceil($total/$size));
        $page=max(1,min($pages,$page));
        return ['total'=>$total,'page'=>$page,'pages'=>$pages,
            'rows'=>array_slice(self::query($filters,$page,$size,$now,false),0,$size)];
    }
    public static function observedLatest(string $identity): ?array
    {
        if (!preg_match('/\A[a-f0-9]{64}\z/D',$identity)) throw new \InvalidArgumentException('Identity');
        global $wpdb;
        $table=self::table();
        if (!self::exists($table)) {
            if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
            return null;
        }
        $r=$wpdb->get_row($wpdb->prepare("SELECT identity,observed_at,payload,digest FROM $table WHERE identity=%s ORDER BY observed_at DESC LIMIT 1",$identity),ARRAY_A);
        if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
        if ($r!==null && !hash_equals($r['digest'],hash('sha256',$r['payload']))) throw new \RuntimeException('Digest');
        return $r;
    }
    public static function observedPage(int $page=1): array
    {
        global $wpdb;
        $exists=self::exists(self::table());
        if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
        return $exists?self::browse([], $page):[];
    }
    /** Read-only aggregate, independent of filters and without loading product payloads. */
    public static function summary(): array
    {
        return self::memo('summary',static function(): array {
        if (!current_user_can(AdminPanel::CAPABILITY)) throw new \RuntimeException('Access');
        global $wpdb;
        $prior=$wpdb->suppress_errors(true);
        try {
            $table=self::table();
            if (!self::exists($table)) {
                if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
                return ['products'=>0,'observations'=>0,'latest'=>null,'reference'=>self::CATALOG_REFERENCE];
            }
            $row=$wpdb->get_row("SELECT COUNT(*) observations,COUNT(DISTINCT identity) products,MAX(observed_at) latest FROM `$table`",ARRAY_A);
            if (!is_array($row) || $wpdb->last_error!=='') throw new \RuntimeException('Read');
            return ['products'=>(int)$row['products'],'observations'=>(int)$row['observations'],'latest'=>$row['latest'],'reference'=>self::CATALOG_REFERENCE];
        } finally { $wpdb->suppress_errors($prior); }
        });
    }
    private static function filters(): array
    {
        $f=[];
        foreach (['bk_q','bk_category','bk_warehouse'] as $k) {
            $v=self::param($k);$f[$k]=strlen($v)<=480?$v:'';
        }
        $stock=self::param('bk_stock');
        $f['bk_stock']=in_array($stock,['positive','zero','unknown'],true)?$stock:'';
        $sort=self::param('bk_sort');
        $f['bk_sort']=isset(self::SORTS[$sort])?$sort:'recent';
        $f['bk_view']=self::param('bk_view')==='cards'?'cards':'table';
        return $f;
    }
    /** Only validated common GET filters cross between observed product views. */
    public static function sharedFilters(array $filters): array
    {
        $out=[];
        foreach (['bk_q','bk_category','bk_warehouse'] as $key) {
            $value=$filters[$key]??'';
            if (is_string($value) && strlen($value)<=480 && $value!=='') $out[$key]=$value;
        }
        if (in_array($filters['bk_stock']??null,['positive','zero','unknown'],true)) $out['bk_stock']=$filters['bk_stock'];
        if (is_string($filters['bk_sort']??null) && isset(self::SORTS[$filters['bk_sort']])) $out['bk_sort']=$filters['bk_sort'];
        return $out;
    }

    private static function filterForm(array $f): void
    {
        echo '<form method="get" action="'.esc_url(admin_url('admin.php')).'" class="bk-card bk-product-filters"><input type="hidden" name="page" value="'.esc_attr(self::SLUG).'">';
        echo '<input type="hidden" name="bk_view" value="'.esc_attr($f['bk_view']).'"><div class="bk-filters">';
        foreach (['bk_q'=>'Nombre, ID o SKU','bk_category'=>'Categoría exacta','bk_warehouse'=>'Bodega exacta'] as $k=>$label) {
            echo '<label for="'.esc_attr($k).'">'.esc_html($label).'<input id="'.esc_attr($k).'" name="'.esc_attr($k).'" maxlength="120" value="'.esc_attr($f[$k]).'"></label>';
        }
        $stockLabels=[''=>'Todo el stock','positive'=>'Con stock','zero'=>'Sin stock','unknown'=>'Desconocido'];
        foreach (['bk_stock'=>$stockLabels,'bk_sort'=>self::SORTS] as $key=>$choices) {
            echo '<label for="'.esc_attr($key).'">'.esc_html($key==='bk_stock'?'Disponibilidad':'Orden').'<select id="'.esc_attr($key).'" name="'.esc_attr($key).'">';
            foreach ($choices as $v=>$label) echo '<option value="'.esc_attr($v).'"'.selected($f[$key],$v,false).'>'.esc_html($label).'</option>';
            echo '</select></label>';
        }
        $active=[];
        if (($f['bk_q']??'')!=='') $active[]='búsqueda «'.$f['bk_q'].'»';
        if (($f['bk_category']??'')!=='') $active[]='categoría «'.$f['bk_category'].'»';
        if (($f['bk_warehouse']??'')!=='') $active[]='bodega «'.$f['bk_warehouse'].'»';
        if (($f['bk_stock']??'')!=='') $active[]='disponibilidad «'.($stockLabels[$f['bk_stock']]??$f['bk_stock']).'»';
        echo '<div class="bk-product__actions">';
        submit_button('Aplicar filtros','primary','bk_filter',false);
        if ($active) {
            $clear=['page'=>self::SLUG];
            if (self::param('bk_view')!=='') $clear['bk_view']=$f['bk_view'];
            echo ' <a class="button" href="'.esc_url(add_query_arg($clear,admin_url('admin.php'))).'">Limpiar filtros</a>';
        }
        echo '</div></div>';
        if ($active) echo '<p class="bk-muted">'.esc_html('Filtros activos: '.implode(', ',$active)).'</p>';
        echo '</form>';
    }
    private static function number($n,bool $delta=false): string
    {
        if ($n===null) return $delta?'Sin comparación':'Desconocido';
        $n=(int)$n;
        return ($delta&&$n>0?'+':'').number_format($n,0,',','.');
    }
    private static function localTime(string $utc): string
    {
        return (new \DateTimeImmutable($utc))->setTimezone(new \DateTimeZone('America/Bogota'))->format('d/m/Y H:i:s');
    }
    /** Cards and table share the same bounded query and pagination. No remote image requests. */
    private static function renderCards(array $rows,array $context,array $media=[]): void
    {
        echo '<div class="bk-product-grid">';
        foreach ($rows as $r) {
            $v=json_decode($r['payload'],true,12,JSON_THROW_ON_ERROR);
            $stock=$v['display_stock'];
            $stockText=$stock===null?'Stock desconocido':($stock===0?'Sin stock reportado':self::number($stock).' unidades reportadas');
            $tone=$stock===null?'muted':($stock===0?'warning':'success');
            $spread=$v['display_price']===null||$v['suggested_price']===null?null:$v['suggested_price']-$v['display_price'];
            echo '<article class="bk-product"><div class="bk-product__top">'.AdminCharts::badge($stockText,$tone)
                .'<span class="bk-muted">ID '.esc_html($v['external_id']).'</span></div>';
            echo '<h3>'.esc_html($v['title']).'</h3><p class="bk-muted">SKU: '.esc_html($v['sku']!==''?$v['sku']:'Sin dato').'</p>';
            echo '<p class="bk-product__meta">'.esc_html(implode(' · ',array_filter([$v['category'],$v['warehouse'],$v['store']],static fn($x)=>$x!==''))).'</p>';
            echo '<dl class="bk-product__metrics"><div><dt>Precio mostrado</dt><dd>'.esc_html(self::number($v['display_price'])).'</dd></div>'
                .'<div><dt>Precio sugerido</dt><dd>'.esc_html(self::number($v['suggested_price'])).'</dd></div>'
                .'<div><dt>Diferencia de precios</dt><dd>'.esc_html(self::number($spread)).'</dd></div>'
                .'<div><dt>Variación precio / stock</dt><dd>'.esc_html(self::number($r['price_delta']??null,true).' / '.self::number($r['stock_delta']??null,true)).'</dd></div></dl>';
            echo '<p class="bk-muted">Captura Colombia: '.esc_html(self::localTime($r['observed_at'])).' · Moneda no certificada</p>';
            $m=$media[$r['identity']]??null;
            if (is_array($m)&&($m['supplier_mismatch']??false)) {
                echo '<p class="bk-muted">Media oculta: el proveedor no coincide con la observación.</p>';
            } elseif (is_array($m)) {
                $mediaStates=['pendiente'=>'Pendiente','reservado'=>'Pendiente (intento en curso)','disponible'=>'Disponible','no_disponible'=>'Sin imagen','obsoleto'=>'Disponible, referencia obsoleta','error_transitorio'=>'Error temporal'];
                echo '<p class="bk-muted">Media: '.esc_html($mediaStates[$m['state']]??'Estado no disponible');
                if ($m['stale']) echo ' · Aviso: referencia con más de 30 días';
                if ($m['truncated']) echo ' · Galería parcial: '.esc_html((string)($m['truncation_reason']??'tope'));
                echo '</p>';
                if ($m['refs']) {
                    echo '<ul class="bk-media-refs">';
                    foreach ($m['refs'] as $ref) {
                        echo '<li>'.esc_html('#'.(int)$ref['position'].' '.$ref['host'].' · '.$ref['role']).': <a href="'.esc_url($ref['url']).'" target="_blank" rel="noopener noreferrer">'.esc_html($ref['url']).'</a></li>';
                    }
                    echo '</ul>';
                }
            }
            echo '<div class="bk-product__actions"><a class="button button-primary" href="'.esc_url(add_query_arg(self::sharedFilters($context),ObservedMarketEvidence::url($r['identity']))).'">Abrir expediente</a>'
                .'<a class="button" href="'.esc_url(add_query_arg(array_merge($context,['page'=>self::SLUG,'bk_history'=>$r['identity']]),admin_url('admin.php'))).'">Ver historial</a></div></article>';
        }
        echo '</div>';
        if (!$rows) echo '<div class="bk-empty-state"><strong>Sin observaciones para estos filtros.</strong><span>Prueba con otros criterios o limpia los filtros.</span></div>';
    }
    // The browser can request a single bounded traversal. Only the separately
    // reviewed host policy/identity may authorize actual supplier calls.
    private const CENSUS_REQUEST = 'bakata_catalog_census_request_v1';
    private const CENSUS_PAUSE = 'bakata_catalog_census_pause_v1';

    public static function censusRequestValid($r,int $now): bool
    {
        return is_array($r) && array_keys($r)===['schema','request_id','operator_id','requested_at','expires_at']
            && $r['schema']==='bakata-catalog-census-request-v1'
            && is_string($r['request_id']) && preg_match('/\Acatalog-[a-f0-9]{32}\z/D',$r['request_id'])===1
            && is_int($r['operator_id']) && $r['operator_id']>0
            && is_int($r['requested_at']) && is_int($r['expires_at'])
            && $r['requested_at']<=$now && $now<$r['expires_at']
            && $r['expires_at']-$r['requested_at']===604800;
    }

    public static function censusRequest(int $now): ?array
    {
        // Read only; CLI transport must use an authorized WP actor.
        if (!current_user_can(AdminPanel::CAPABILITY)) throw new \RuntimeException('Access');
        $r=get_option(self::CENSUS_REQUEST,false);
        if (!self::censusRequestValid($r,$now) || get_option(self::CENSUS_PAUSE,false)!==false
            || get_option(self::CANCEL_OPTION,false)!==false
            || !user_can($r['operator_id'],AdminPanel::CAPABILITY)) return null;
        return $r;
    }

    /** Real local control state; a request is not evidence of an active worker. */
    public static function controlState(int $now): array
    {
        $request=get_option(self::CENSUS_REQUEST,false);
        return ['request'=>self::censusRequestValid($request,$now)?$request:null,
            'paused'=>get_option(self::CENSUS_PAUSE,false)!==false,
            'cancelled'=>get_option(self::CANCEL_OPTION,false)!==false];
    }

    private static function keys(array $value,array $expected): bool
    {
        $actual=array_keys($value);
        sort($actual);
        sort($expected);
        return $actual===$expected;
    }

    private static function count($value,int $max): bool
    {
        return $value===null || (is_int($value) && $value>=0 && $value<=$max);
    }

    private static function stamp($value,int $now): bool
    {
        if ($value===null) return true;
        if (!is_string($value) || preg_match('/\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)\z/D',$value)!==1)
            return false;
        try {
            $at=new \DateTimeImmutable($value);
            return $at->getTimestamp()<=$now+300;
        } catch (\Throwable) {
            return false;
        }
    }

    /** Host-published, bounded, non-secret status contract. Unknown is never replaced by a guess. */
    public static function decodeStatus(string $raw,int $now): array
    {
        if ($raw==='' || strlen($raw)>self::STATUS_MAX_BYTES) throw new \InvalidArgumentException('Size');
        $d=json_decode($raw,true,12,JSON_THROW_ON_ERROR);
        if (!is_array($d) || !self::keys($d,['schema','published_at','source_sha','capture','history','components'])
            || $d['schema']!==self::STATUS_SCHEMA) throw new \InvalidArgumentException('Schema');
        if (!is_int($d['published_at']) || $d['published_at']>$now+300 || $d['published_at']<$now-30*86400)
            throw new \InvalidArgumentException('Time');
        if ($d['source_sha']!==null && (!is_string($d['source_sha']) || preg_match('/\A[0-9a-f]{40}\z/D',$d['source_sha'])!==1))
            throw new \InvalidArgumentException('Source');
        $c=$d['capture'];
        $fields=['discovered','captured_pages','captured_observations','new','updated','unchanged',
            'pending_reference','failed_windows','uncertain_windows','duplicates','repeated_observations',
            'stock_unknown','speed_products_per_hour','last_checkpoint_at','eta_seconds','eta_basis','next_page','state',
            'reference_total','coverage_verified','provider_total_verified','global_snapshot'];
        if (!is_array($c) || !self::keys($c,$fields)) throw new \InvalidArgumentException('Capture');
        foreach (['discovered','captured_pages','captured_observations','new','updated','unchanged',
                  'pending_reference','failed_windows','duplicates','repeated_observations',
                  'stock_unknown'] as $key)
            if (!self::count($c[$key],100000000)) throw new \InvalidArgumentException('Capture count');
        if ($c['uncertain_windows']!==0 && $c['uncertain_windows']!==1) throw new \InvalidArgumentException('Uncertain');
        if ($c['reference_total']!==self::CATALOG_REFERENCE || $c['coverage_verified']!==false
            || $c['provider_total_verified']!==false || $c['global_snapshot']!==false)
            throw new \InvalidArgumentException('Coverage claim');
        if ($c['speed_products_per_hour']!==null && ((!is_int($c['speed_products_per_hour'])
                && !is_float($c['speed_products_per_hour'])) || $c['speed_products_per_hour']<0
                || $c['speed_products_per_hour']>1000000000)) throw new \InvalidArgumentException('Speed');
        if ($c['eta_seconds']!==null && (!is_int($c['eta_seconds']) || $c['eta_seconds']<0 || $c['eta_seconds']>100*366*86400))
            throw new \InvalidArgumentException('ETA');
        if (!in_array($c['eta_basis'],[null,'reference','goal'],true)) throw new \InvalidArgumentException('ETA basis');
        if ($c['next_page']!==null && (!is_int($c['next_page']) || $c['next_page']<1 || $c['next_page']>2000))
            throw new \InvalidArgumentException('Page');
        if (!is_string($c['state']) || preg_match('/\A[a-z][a-z0-9-]{0,39}\z/D',$c['state'])!==1)
            throw new \InvalidArgumentException('State');
        if (!self::stamp($c['last_checkpoint_at'],$now)) throw new \InvalidArgumentException('Checkpoint time');
        $history=$d['history'];
        if (!is_array($history) || !array_is_list($history) || count($history)>20) throw new \InvalidArgumentException('History');
        $window=0;
        foreach ($history as $item) {
            if (!is_array($item) || !self::keys($item,['window','run','kind','pages','products','captured_at','reader_state','aws_services'])
                || !is_int($item['window']) || $item['window']<=$window || $item['window']>2000)
                throw new \InvalidArgumentException('History entry');
            $window=$item['window'];
            if ($item['run']!==null && (!is_string($item['run']) || preg_match('/\A[A-Za-z0-9_-]{1,64}\z/D',$item['run'])!==1))
                throw new \InvalidArgumentException('History run');
            if (!in_array($item['kind'],[null,'historical-seed','runtime'],true) || !self::count($item['pages'],2000)
                || !self::count($item['products'],100000) || !self::stamp($item['captured_at'],$now)
                || !in_array($item['reader_state'],[null,'reader-disabled-verified'],true))
                throw new \InvalidArgumentException('History values');
            if ($item['aws_services']!==null) {
                if (!is_array($item['aws_services']) || !array_is_list($item['aws_services'])
                    || count($item['aws_services'])>4 || count(array_unique($item['aws_services'],SORT_STRING))!==count($item['aws_services'])
                    || array_diff($item['aws_services'],['sts','rolesanywhere','scheduler','secretsmanager'])) 
                    throw new \InvalidArgumentException('History services');
            }
        }
        $components=$d['components'];
        if (!is_array($components) || !self::keys($components,['reader','aws'])
            || !in_array($components['reader'],['unknown','disabled-verified'],true)
            || !is_array($components['aws']) || !self::keys($components['aws'],['sts','rolesanywhere','scheduler','secretsmanager']))
            throw new \InvalidArgumentException('Components');
        foreach ($components['aws'] as $value)
            if (!in_array($value,['unknown','verified'],true)) throw new \InvalidArgumentException('Component value');
        return $d;
    }

    public static function captureStatus(int $now): ?array
    {
        $value=get_option(self::STATUS_OPTION,false);
        if ($value===false) return null;
        try {
            return self::decodeStatus(json_encode($value,JSON_THROW_ON_ERROR),$now);
        } catch (\Throwable) {
            return null;
        }
    }

    /** Called only by the fixed host publisher inside an isolated WP CLI. */
    public static function storeStatus(array $status,int $now): array
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) throw new \RuntimeException('Access');
        $decoded=self::decodeStatus(json_encode($status,JSON_THROW_ON_ERROR),$now);
        $existing=get_option(self::STATUS_OPTION,false);
        if ($existing!==false) {
            try {
                $old=self::decodeStatus(json_encode($existing,JSON_THROW_ON_ERROR),$now);
            } catch (\Throwable) {
                // An expired or corrupt old snapshot cannot block a fresh validated one.
                $old=null;
            }
            if ($old!==null && $old['published_at']>$decoded['published_at'])
                throw new \InvalidArgumentException('Stale status');
        }
        update_option(self::STATUS_OPTION,$decoded,false);
        if (get_option(self::STATUS_OPTION) !== $decoded) throw new \RuntimeException('Status readback');
        return ['state'=>'status-recorded','published_at'=>$decoded['published_at']];
    }

    public static function submitCensusRequest(): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY) || ($_SERVER['REQUEST_METHOD']??'')!=='POST')
            wp_die('Acceso no autorizado.','',['response'=>403]);
        check_admin_referer('bakata_catalog_census_request');
        $mode=$_POST['bk_census_action']??null;
        if (!is_string($mode) || !in_array($mode,['start','pause','resume','cancel'],true))
            wp_die('Solicitud inválida.','',['response'=>400]);
        global $wpdb;
        $lock='bk_census_request_'.substr(hash('sha256',DB_NAME.':'.$wpdb->options),0,40);
        if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,3)',$lock))!=='1')
            wp_die('Control de censo ocupado.','',['response'=>503]);
        try {
            // Do not replace a consumed or uncertain request. A new round needs
            // reconciliation and a fresh root policy; no budget reset from WP.
            foreach ([self::CENSUS_REQUEST,self::CENSUS_PAUSE,self::CANCEL_OPTION] as $option)
                wp_cache_delete($option,'options');
            wp_cache_delete('notoptions','options');
            $existing=get_option(self::CENSUS_REQUEST,false);
            $paused=get_option(self::CENSUS_PAUSE,false)!==false;
            $cancelled=get_option(self::CANCEL_OPTION,false)!==false;
            if ($mode==='start' && $existing===false && !$paused && !$cancelled) {
                $now=time();
                if (!add_option(self::CENSUS_REQUEST,['schema'=>'bakata-catalog-census-request-v1',
                    'request_id'=>'catalog-'.bin2hex(random_bytes(16)),'operator_id'=>get_current_user_id(),
                    'requested_at'=>$now,'expires_at'=>$now+604800],'',false))
                    throw new \RuntimeException('Request not confirmed');
            } elseif ($mode==='pause' && $existing!==false && !$paused && !$cancelled) {
                if (!add_option(self::CENSUS_PAUSE,1,'',false)) throw new \RuntimeException('Pause not confirmed');
            } elseif ($mode==='resume' && $existing!==false && $paused && !$cancelled) {
                if (!delete_option(self::CENSUS_PAUSE) || get_option(self::CENSUS_PAUSE,false)!==false)
                    throw new \RuntimeException('Resume not confirmed');
            } elseif ($mode==='cancel' && $existing!==false && !$cancelled) {
                // Blocks new windows; never interrupts a reserved one.
                if (!add_option(self::CANCEL_OPTION,['schema'=>'bakata-catalog-census-cancel-v1',
                    'request_id'=>$existing['request_id'],'operator_id'=>get_current_user_id(),
                    'requested_at'=>time()],'',false)) throw new \RuntimeException('Cancel not confirmed');
            }
        } catch (\Throwable) {
            wp_die('Solicitud no confirmada. Revisa el estado antes de repetir.','',['response'=>503]);
        } finally { $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$lock)); }
        wp_safe_redirect(admin_url('admin.php?page='.self::CAPTURE_SLUG),303);
        exit;
    }

    private static function renderCensusRequest(): void
    {
        $raw=get_option(self::CENSUS_REQUEST,false);
        $state=self::controlState(time());
        $request=$state['request'];
        echo '<section class="bk-card" id="bk-capture-controls"><h2>Control de captura completa</h2>';
        echo '<p>Recorrido por lotes del catálogo Dropi. No publica productos ni envía pedidos. Los botones registran señales locales; la ejecución depende de la política admitida y del lector operativo.</p>';
        if ($state['cancelled']) {
            $censusBadge=['Solicitud de censo: Cancelada','error'];
        } elseif ($request!==null && $state['paused']) {
            $censusBadge=['Solicitud de censo: En pausa','warning'];
        } elseif ($request!==null) {
            $censusBadge=['Solicitud de censo: Activa','success'];
        } else {
            $censusBadge=['Solicitud de censo: Sin solicitud activa','muted'];
        }
        echo '<p>'.AdminCharts::badge($censusBadge[0],$censusBadge[1]).'</p>';
        if ($state['cancelled']) {
            echo '<p role="status"><strong>Cancelación registrada.</strong> No se reservarán nuevas ventanas; una ventana ya reservada no se interrumpe. Requiere conciliación del operador antes de otra ronda.</p>';
        } elseif ($request!==null && $state['paused']) {
            echo '<p role="status"><strong>Captura pausada.</strong> No se reservarán nuevas ventanas. Referencia: <code>'.esc_html($request['request_id']).'</code></p>';
        } elseif ($request!==null) {
            echo '<p role="status"><strong>Solicitud activa.</strong> La ejecución depende de la política y del lector operativo; no confirma que haya una lectura en curso. Referencia: <code>'.esc_html($request['request_id']).'</code></p>';
        } elseif ($raw===false) {
            echo '<p role="status">Sin solicitud de captura.</p>';
        } else {
            echo '<p role="status">Solicitud vencida o no válida. Requiere conciliación del operador.</p>';
        }
        $actions=[];
        if ($raw===false && !$state['paused'] && !$state['cancelled'])
            $actions['start']=['Iniciar captura completa','button button-primary'];
        if ($request!==null && !$state['paused'] && !$state['cancelled'])
            $actions['pause']=['Pausar','button'];
        if ($request!==null && $state['paused'] && !$state['cancelled'])
            $actions['resume']=['Reanudar','button button-primary'];
        if ($request!==null && !$state['cancelled'])
            $actions['cancel']=['Cancelar de forma segura','button'];
        if ($actions) {
            echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'">';
            wp_nonce_field('bakata_catalog_census_request');
            echo '<input type="hidden" name="action" value="bakata_catalog_census_request">';
            foreach ($actions as $mode=>[$label,$class])
                echo '<button type="submit" class="'.esc_attr($class).'" name="bk_census_action" value="'.esc_attr($mode).'">'.esc_html($label).'</button> ';
            echo '</form>';
        }
        echo '<p class="bk-muted">Pausar o cancelar impide nuevas ventanas; no interrumpe una solicitud ya reservada ni reinicia el presupuesto. Reanudar solo retira la pausa local.</p>';
        echo '<p><a class="button" href="'.esc_url(admin_url('admin.php?page='.self::CAPTURE_SLUG)).'">Actualizar estado</a> <a class="button" href="'.esc_url(admin_url('admin.php?page='.self::SLUG)).'">Actualizar catálogo</a></p></section>';
    }

    private static function duration(?int $seconds): string
    {
        if ($seconds===null) return 'Sin datos suficientes';
        if ($seconds<60) return $seconds.' s';
        $hours=intdiv($seconds,3600);
        $minutes=intdiv($seconds%3600,60);
        if ($hours>=24) return intdiv($hours,24).' d '.($hours%24).' h';
        return ($hours>0?$hours.' h ':'').$minutes.' min';
    }

    /** Real host-published telemetry only; absence is shown as unknown. */
    private static function renderCaptureStatus(int $now): void
    {
        echo '<section class="bk-card" id="bk-capture-telemetry"><h2 id="bk-capture-telemetry-heading">Telemetría del coordinador</h2>';
        $status=self::captureStatus($now);
        if ($status===null) {
            echo AdminCharts::emptyState('Sin telemetría publicada por el coordinador','No se muestran valores simulados. Una solicitud de lectura no confirma que un trabajador esté activo.').'</section>';
            return;
        }
        $c=$status['capture'];
        $states=['ready'=>'Listo','incomplete'=>'Incompleto: requiere conciliación',
            'terminal-page-observed'=>'Fin del proveedor observado','page-ceiling-reached'=>'Techo de páginas alcanzado',
            'goal-reached'=>'Meta de productos alcanzada','adopting'=>'Adoptando evidencia existente'];
        echo '<p role="status">Estado: <strong>'.esc_html($states[$c['state']]??'Estado desconocido').'</strong> · Última actualización de telemetría (UTC): '.esc_html(gmdate('Y-m-d H:i:s',$status['published_at'])).'</p>';
        echo AdminCharts::kpis([
            ['label'=>'Descubiertos','value'=>self::number($c['discovered']),'hint'=>'Identidades únicas del recorrido','tone'=>'primary'],
            ['label'=>'Capturados','value'=>self::number($c['captured_observations']),'hint'=>'Observaciones archivadas y publicadas'],
            ['label'=>'Actualizados','value'=>self::number($c['updated']),'hint'=>'Identidades con cambios'],
            ['label'=>'Pendientes (referencia)','value'=>self::number($c['pending_reference']),'hint'=>'No es un total del proveedor','tone'=>'muted'],
            ['label'=>'Fallidos','value'=>self::number($c['failed_windows']),'hint'=>'Ventanas con error','tone'=>$c['failed_windows']?'warning':'muted'],
            ['label'=>'Duplicados','value'=>self::number($c['duplicates']),'hint'=>'Conflictos rechazados'],
            ['label'=>'Velocidad','value'=>$c['speed_products_per_hour']===null?'Sin datos':number_format($c['speed_products_per_hour'],0,',','.').' prod/h','hint'=>'Tasa observada del archivo','tone'=>'muted'],
            ['label'=>'Tiempo estimado','value'=>self::duration($c['eta_seconds']),'hint'=>$c['eta_basis']==='goal'?'Hacia la meta aprobada':($c['eta_basis']==='reference'?'Hacia la referencia de 9.999':'Requiere más datos'),'tone'=>'muted'],
        ]);
        $reference=$c['reference_total'];
        $discovered=$c['discovered']??0;
        $pct=number_format(min(100,$discovered*100/$reference),2,',','.');
        echo '<p>Descubiertos respecto a la referencia: '.esc_html($pct).'% <progress aria-labelledby="bk-capture-telemetry-heading" id="bk-capture-run-progress" value="'.esc_attr((string)min($discovered,$reference)).'" max="'.esc_attr((string)$reference).'">'.esc_html($pct).'%</progress></p>';
        echo '<p>Último checkpoint (UTC): '.esc_html($c['last_checkpoint_at']??'Desconocido').' · Próxima página: '.esc_html($c['next_page']===null?'Sin continuación':(string)$c['next_page']).' · Ventanas inciertas: '.esc_html((string)$c['uncertain_windows']).'</p>';
        echo '<p class="bk-muted">Productos descubiertos, observaciones capturadas y actualizaciones son registros distintos. La referencia 9.999 es del operador, no un total certificado; la cobertura y el total del proveedor siguen sin verificarse.</p>';
        echo '<h3>Componentes del lector</h3><ul>';
        echo '<li>Lector: '.esc_html($status['components']['reader']==='disabled-verified'?'Deshabilitado y verificado en la última ventana':'Sin verificación publicada').'</li>';
        foreach ($status['components']['aws'] as $name=>$value)
            echo '<li>AWS '.esc_html($name).': '.esc_html($value==='verified'?'Verificado en una ventana':'Sin verificación publicada').'</li>';
        echo '</ul>';
        echo '<h3>Historial de ejecuciones</h3>';
        if (!$status['history']) {
            echo '<p>Sin ventanas adoptadas en el historial.</p>';
        } else {
            echo '<div class="bk-scroll"><table class="widefat striped"><caption class="screen-reader-text">Historial de ejecuciones</caption><thead><tr><th scope="col">Ventana</th><th scope="col">Tipo</th><th scope="col">Páginas</th><th scope="col">Productos</th><th scope="col">Capturada (UTC)</th><th scope="col">Lector</th><th scope="col">Servicios AWS</th></tr></thead><tbody>';
            foreach ($status['history'] as $entry) {
                echo '<tr><td>'.esc_html((string)$entry['window']).'</td><td>'.esc_html($entry['kind']??'Desconocido').'</td>'
                    .'<td>'.esc_html(self::number($entry['pages'])).'</td><td>'.esc_html(self::number($entry['products'])).'</td>'
                    .'<td>'.esc_html($entry['captured_at']??'Desconocido').'</td>'
                    .'<td>'.esc_html($entry['reader_state']==='reader-disabled-verified'?'Deshabilitado verificado':'Sin verificación').'</td>'
                    .'<td>'.esc_html($entry['aws_services']===null?'Desconocido':implode(', ',$entry['aws_services'])).'</td></tr>';
            }
            echo '</tbody></table></div>';
        }
        echo '<p>Errores y evidencias: '.esc_html((string)$c['failed_windows']).' ventanas fallidas, '.esc_html((string)$c['uncertain_windows']).' inciertas. <a href="'.esc_url(admin_url('admin.php?page=bakata-funnel&bk_status=blocked')).'">Ver candidatos retenidos</a> · <a href="'.esc_url(admin_url('admin.php?page='.self::SLUG)).'">Ver catálogo registrado</a></p>';
        echo '</section>';
    }

    /** Separate the control request from the catalog's observation/history view. */
    public static function renderCapture(): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) wp_die('Acceso no autorizado.','',['response'=>403]);
        echo '<div class="wrap bk-intel">'.AdminCharts::header('Captura de productos','Control de lectura por lotes del catálogo Dropi. Los productos registrados no son productos publicados en la tienda.');
        echo '<p><a class="button" href="'.esc_url(admin_url('admin.php?page='.self::CAPTURE_SLUG)).'">Actualizar estado</a> <a class="button" href="'.esc_url(admin_url('admin.php?page='.self::SLUG)).'">Ver catálogo</a></p>';
        echo '<section class="bk-card" id="bk-capture-progress"><h2 id="bk-capture-registered-heading">Catálogo registrado</h2>';
        try {
            $summary=self::summary();
            $products=$summary['products'];
            $reference=self::CATALOG_REFERENCE;
            $pct=number_format(min(100,$products*100/$reference),2,',','.');
            echo AdminCharts::kpis([
                ['label'=>'Productos registrados','value'=>number_format($products,0,',','.'),'hint'=>'Identidades únicas en WordPress.','tone'=>'primary'],
                ['label'=>'Observaciones conservadas','value'=>number_format($summary['observations'],0,',','.'),'hint'=>'Incluye revisiones históricas.','tone'=>'primary'],
                ['label'=>'Referencia del catálogo','value'=>number_format($reference,0,',','.'),'hint'=>'Referencia informada por el operador; no total certificado.','tone'=>'muted'],
            ]);
            echo '<p>Avance respecto a la referencia: '.esc_html($pct).'% <progress aria-labelledby="bk-capture-registered-heading" id="bk-capture-reference-progress" value="'.esc_attr((string)min($products,$reference)).'" max="'.esc_attr((string)$reference).'">'.esc_html($pct).'%</progress></p>';
            echo '<p>Última observación (UTC): '.esc_html($summary['latest']??'Sin observaciones').'</p>';
            echo '<p class="bk-muted">Esta proporción no certifica cobertura, disponibilidad actual ni el avance de una corrida. El final del proveedor debe verificarse independientemente.</p>';
        } catch (\Throwable) {
            echo '<p role="status">No se pudo consultar el catálogo registrado. Progreso desconocido.</p>';
        }
        echo '</section>';
        self::renderCaptureStatus(time());
        self::renderCensusRequest();
        echo '</div>';
    }

    /** Explicit on-demand local review. One bounded read; never queries Dropi. */
    /** Render the same audited population; no second catalog read. */
    private static function opportunityDashboard(array $r): void
    {
        $states=$r['states'];$quality=$r['quality'];$d=$r['dashboard'];
        echo '<h3>Distribución de oportunidades preliminares</h3>';
        echo AdminCharts::donut('Preselección',[
            ['label'=>'Candidatos preliminares','value'=>$states['eligible'],'tone'=>'success'],
            ['label'=>'Requieren evidencia','value'=>$states['needs_evidence'],'tone'=>'warning'],
            ['label'=>'Fuera de filtros','value'=>$states['below_filter'],'tone'=>'muted'],
        ]);
        echo AdminCharts::donut('Stock observado',[
            ['label'=>'Positivo','value'=>$quality['stock_positive'],'tone'=>'success'],
            ['label'=>'Cero','value'=>$quality['stock_zero'],'tone'=>'muted'],
            ['label'=>'Desconocido','value'=>$quality['stock_unknown'],'tone'=>'warning'],
        ]);
        $labels=['unknown'=>'Sin dato','zero'=>'Cero','under_60000'=>'Menos de 60.000','60000_to_99999'=>'60.000–99.999','100000_to_150000'=>'100.000–150.000','over_150000'=>'Más de 150.000'];
        $bars=[];
        foreach ($d['suggested_price_bands'] as $k=>$count) $bars[]=['label'=>$labels[$k],'value'=>$count];
        echo AdminCharts::bars('Distribución del precio sugerido mostrado',$bars,'Rangos fijos de referencia; moneda y costo real deben confirmarse.');
        foreach (['categories'=>'Categorías informadas (combinación exacta)','warehouses'=>'Bodegas informadas'] as $key=>$title) {
            $g=$d[$key];
            echo '<h3>'.esc_html($title).'</h3><p>'.esc_html((string)$g['distinct']).' etiquetas distintas no vacías. Top 10 por cantidad de candidatos; «Otras» y «Sin dato» completan la población. No acredita identidad o fiabilidad del proveedor.</p>';
            echo '<table class="widefat striped"><caption class="screen-reader-text">'.esc_html($title).'</caption><thead><tr><th scope="col">Grupo</th><th scope="col">Productos</th><th scope="col">Candidatos</th><th scope="col">Requieren evidencia</th><th scope="col">Fuera de filtros</th><th scope="col">Stock desconocido</th><th scope="col">% candidatos</th></tr></thead><tbody>';
            $render=static function(string $label,array $v): void {
                echo '<tr><th scope="row">'.esc_html($label).'</th>';
                foreach (['products','eligible','needs_evidence','below_filter','stock_unknown'] as $field) echo '<td>'.esc_html(self::number($v[$field])).'</td>';
                echo '<td>'.esc_html($v['products']?number_format(100*$v['eligible']/$v['products'],1,',','.').'%':'—').'</td></tr>';
            };
            foreach ($g['top'] as $v) $render($v['label'],$v);
            if ($g['other']['products']) $render('Otras (agrupadas)',$g['other']);
            if ($g['missing']!==null) $render('Sin dato (campo vacío)',$g['missing']);
            if (!$g['top']&&!$g['other']['products']&&$g['missing']===null) echo '<tr><td colspan="7">Sin observaciones.</td></tr>';
            echo '</tbody></table>';
        }
        echo '<h3>Motivos para revisar o excluir</h3><p>Un producto puede tener varios motivos. No son grupos exclusivos.</p>';
        $labels=['stale_or_future'=>'Fecha caduca o futura','stock_unknown'=>'Stock desconocido','price_unknown_or_zero'=>'Mostrado desconocido o cero','suggested_unknown_or_zero'=>'Sugerido desconocido o cero','stock_below_min'=>'Stock inferior al mínimo','suggested_outside_range'=>'Sugerido fuera del rango','spread_below_min'=>'Diferencia inferior al mínimo'];
        $bars=[];foreach ($r['reasons'] as $k=>$count) $bars[]=['label'=>$labels[$k],'value'=>$count];
        echo AdminCharts::bars('Motivos de filtro',$bars);
    }

    public static function exportLatest(): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) wp_die('Acceso no autorizado.','',['response'=>403]);
        if (($_SERVER['REQUEST_METHOD']??'')!=='POST') wp_die('Método no permitido.','',['response'=>405]);
        check_admin_referer('bakata_visible_catalog_export');
        require_once __DIR__.'/VisibleCatalogExport.php';
        global $wpdb;
        $prior=$wpdb->suppress_errors(true);
        try {
            $table=self::table();
            if (!self::exists($table)) throw new \RuntimeException('Missing table');
            // One consistent SELECT. Bound bytes before returning payloads to PHP.
            // Oversize snapshots return metadata only, never silently truncate.
            $rows=$wpdb->get_results("SET STATEMENT max_statement_time=5 FOR
                SELECT identity,observed_at,digest,
                    CASE WHEN n<=10000 AND total_bytes<=8388608 AND largest<=16384 THEN payload ELSE NULL END payload,
                    n,total_bytes,largest
                FROM (SELECT b.*,COUNT(*) OVER () n,SUM(OCTET_LENGTH(payload)) OVER () total_bytes,
                    MAX(OCTET_LENGTH(payload)) OVER () largest
                    FROM (SELECT t.identity,t.observed_at,t.digest,t.payload
                    FROM $table t JOIN (SELECT identity,MAX(observed_at) latest_at FROM $table GROUP BY identity) l
                    ON l.identity=t.identity AND l.latest_at=t.observed_at
                    ORDER BY t.identity LIMIT 10001) b) bounded ORDER BY identity",ARRAY_A);
            if (!is_array($rows)||$wpdb->last_error!==''||count($rows)>VisibleCatalogExport::LIMIT
                ||($rows&&((int)$rows[0]['n']!==count($rows)||(int)$rows[0]['total_bytes']>VisibleCatalogExport::RAW_LIMIT||(int)$rows[0]['largest']>16384)))
                throw new \RuntimeException('Export scope');
            $body=VisibleCatalogExport::encode($rows,time());
            unset($rows);
        } catch (\Throwable) {
            wp_die('No se pudo preparar la exportación íntegra dentro de los límites. No se descargaron datos parciales.','',['response'=>503]);
        } finally {
            $wpdb->suppress_errors($prior);
        }
        if (headers_sent()) wp_die('No se pudo iniciar la descarga.','',['response'=>503]);
        nocache_headers();
        header('Cache-Control: private, no-store, max-age=0',true);
        header('Content-Type: application/json; charset=utf-8');
        header('X-Content-Type-Options: nosniff');
        header('Content-Disposition: attachment; filename="bakata-catalogo-'.gmdate('Ymd-His').'.json"');
        echo $body;
        exit;
    }

    private static function renderQuality(string $table): void
    {
        global $wpdb;
        require_once __DIR__.'/VisibleCatalogQuality.php';
        // The catalog has a 100,000-observation cap. Refuse an oversized latest set
        // rather than silently analyzing a partial population.
        $rows=$wpdb->get_results("SET STATEMENT max_statement_time=3 FOR SELECT t.identity,t.observed_at,t.digest,t.payload
            FROM $table t JOIN (SELECT identity,MAX(observed_at) latest_at FROM $table GROUP BY identity) l
            ON l.identity=t.identity AND l.latest_at=t.observed_at
            ORDER BY t.identity LIMIT 10001",ARRAY_A);
        if (!is_array($rows)||$wpdb->last_error!=='') throw new \RuntimeException('Quality read');
        $r=VisibleCatalogQuality::report($rows,time());unset($rows);
        echo '<section class="bk-card"><h2>Calidad y preselección comercial</h2>';
        echo '<p>Última observación por identidad local. No acredita cobertura completa de Dropi, costo final, demanda ni rentabilidad. Filtros provisionales: stock ≥20, sugerido 60.000–150.000 y diferencia ≥30.000. Vigencia 24 h.</p>';
        echo AdminCharts::kpis([
            ['label'=>'Productos analizados','value'=>self::number($r['products'])],
            ['label'=>'Candidatos preliminares','value'=>self::number($r['states']['eligible'])],
            ['label'=>'Requieren evidencia','value'=>self::number($r['states']['needs_evidence'])],
            ['label'=>'Fuera de filtros','value'=>self::number($r['states']['below_filter'])],
        ]);
        self::opportunityDashboard($r);
        $labels=['sku_missing'=>'Sin SKU','category_missing'=>'Sin categoría','warehouse_missing'=>'Sin bodega','price_missing'=>'Precio mostrado desconocido','price_zero'=>'Precio mostrado cero','suggested_missing'=>'Sugerido desconocido','suggested_zero'=>'Sugerido cero','stock_unknown'=>'Stock desconocido','stock_zero'=>'Stock cero','stock_positive'=>'Stock positivo','suggested_below_price'=>'Sugerido inferior al mostrado','stale'=>'Observación caduca','future'=>'Fecha futura','duplicate_sku_products'=>'Productos con SKU repetido en la misma tienda'];
        echo '<p>Las señales de calidad pueden solaparse; SKU repetido no implica producto duplicado.</p><table class="widefat striped"><caption class="screen-reader-text">Señales de calidad</caption><thead><tr><th scope="col">Señal</th><th scope="col">Productos</th></tr></thead><tbody>';
        foreach ($r['quality'] as $k=>$v) echo '<tr><td>'.esc_html($labels[$k]).'</td><td>'.esc_html(self::number($v)).'</td></tr>';
        echo '</tbody></table><h3>Hasta 50 candidatos para investigar</h3><p>Orden por diferencia de precios y stock, no por demanda ni margen neto.</p>';
        require_once __DIR__.'/VisibleCatalogResearch.php';
        $research=VisibleCatalogResearch::queue($r['shortlist'],[ObservedResearchRequest::class,'pageRequests'],[ObservedResearchAttempt::class,'pageAttempts']);
        $rl=['not_requested'=>'Sin solicitud','pending'=>'Solicitud registrada, no enviada','reserved'=>'Intento reservado','completed'=>'Búsqueda finalizada, por revisar','uncertain'=>'Resultado incierto','unavailable'=>'Estado no disponible'];
        $bars=[];foreach ($research['counts'] as $k=>$count) $bars[]=['label'=>$rl[$k],'value'=>$count];
        echo AdminCharts::bars('Estado de investigación de los finalistas',$bars,'Solo las observaciones exactas de esta lista. No prueba equivalencia ni autorización de ejecución.');
        require_once __DIR__.'/TrendRadarPublishedView.php';
        $now=time();$trend=TrendRadarPublishedView::join($r['shortlist'],TrendRadarPublishedView::read($now),$now);
        $bars=[];$tl=TrendRadarPublishedView::labels();
        foreach ($trend['counts'] as $k=>$count) $bars[]=['label'=>$tl[$k]??'Estado no disponible','value'=>$count];
        echo AdminCharts::bars('Trend Radar · señales internacionales',$bars,'Solo finalistas actuales con evidencia local revisada; no ventas, margen ni saturación verificados.');


        echo '<table class="widefat striped"><caption class="screen-reader-text">Hasta 50 candidatos para investigar</caption><thead><tr><th scope="col">Producto</th><th scope="col">Mostrado</th><th scope="col">Sugerido</th><th scope="col">Diferencia</th><th scope="col">Stock</th><th scope="col">Investigación</th><th scope="col">Trend Radar</th><th scope="col">Expediente</th></tr></thead><tbody>';
        foreach ($r['shortlist'] as $v) {
            echo '<tr><td>'.esc_html($v['external_id'].' · '.$v['title']).'</td>';
            foreach (['price','suggested','spread','stock'] as $k) echo '<td>'.esc_html(self::number($v[$k])).'</td>';
            $rs=$research['rows'][$v['identity']];
            $presentation=FunnelPanel::researchPresentation($rs['request'],$rs['attempt'],$rs['state']!=='unavailable');
            echo '<td>'.AdminCharts::badge($presentation['label'],$presentation['tone']).'</td>';
            echo '<td>'.TrendRadarPublishedView::cell($trend['rows'][$v['identity']]).'</td>';
            echo '<td><a href="'.esc_url(ObservedMarketEvidence::url($v['identity'])).'">Investigar</a> · <a href="'.esc_url(add_query_arg(['page'=>self::SLUG,'bk_simulation'=>$v['identity']],admin_url('admin.php'))).'">Simular rentabilidad</a></td></tr>';
        }
        if (!$r['shortlist']) echo '<tr><td colspan="8">Sin candidatos que cumplan estos filtros.</td></tr>';
        echo '</tbody></table></section>';
    }

    public static function render(): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) wp_die('Acceso no autorizado.','',['response'=>403]);
        global $wpdb;
        $f=self::filters();
        $page=max(1,min(2000,(int)self::param('bk_page')));
        $context=array_merge($f,['bk_page'=>$page]);
        echo '<div class="wrap bk-intel">'.AdminCharts::header('Catálogo Dropi','Archivo persistente de productos visibles. No publica ni modifica precios o stock de WooCommerce.');
        echo '<div class="bk-product__actions" id="bk-catalog-actions"><a class="button button-primary" href="'.esc_url(admin_url('admin.php?page=dropi-products')).'">Abrir catálogo Dropify</a> <a class="button" href="'.esc_url(add_query_arg(array_merge($context,['page'=>self::SLUG,'bk_history'=>self::param('bk_history'),'bk_return_page'=>max(1,min(2000,(int)(self::param('bk_return_page')?:1)))]),admin_url('admin.php'))).'">Actualizar vista local</a> <a class="button" href="'.esc_url(add_query_arg(array_merge(self::sharedFilters($f),['page'=>FunnelPanel::SLUG]),admin_url('admin.php'))).'">Ver candidatos en el embudo</a></div>';
        echo '<details class="bk-card"><summary>Origen y límites de los datos</summary><p>En una página ya visible de Dropify, pulsa «Guardar / actualizar precios y stock visibles». Las nuevas observaciones se conservan sin borrar el historial. Ese guardado manual no hace consultas adicionales.</p><p>Precios y stock mostrados, no costo final, margen, moneda certificada ni disponibilidad garantizada.</p></details>';
        $prior=$wpdb->suppress_errors(true);
        try {
            $table=self::table();
            if (!self::exists($table)) { echo '<section class="bk-card"><h2>Sin observaciones en este panel</h2><p>El primer guardado crea el archivo persistente.</p></section>'; return; }
            $counts=self::summary();
            echo AdminCharts::kpis([
                ['label'=>'Productos','value'=>self::number($counts['products']),'hint'=>'Identidades distintas'],
                ['label'=>'Observaciones','value'=>self::number($counts['observations']),'hint'=>'Historial acumulado'],
                ['label'=>'Última captura','value'=>$counts['latest']===null?'Sin datos':self::localTime($counts['latest']),'hint'=>'Hora de Colombia','tone'=>'muted'],
            ]);
            echo '<p><a class="button" href="'.esc_url(add_query_arg(['page'=>self::SLUG,'bk_quality'=>'1'],admin_url('admin.php'))).'">Dashboard de oportunidades y calidad</a></p>';
            $simulation=self::param('bk_simulation');
            if ($simulation!=='') {
                require_once __DIR__.'/VisibleCatalogSimulation.php';
                VisibleCatalogSimulation::render($simulation);
                return;
            }
            if (self::param('bk_quality')==='1') {
                self::renderQuality($table);
                return;
            }
            require_once __DIR__.'/VisibleCatalogExport.php';
            VisibleCatalogExport::form();
            $id=self::param('bk_history');
            $offset=($page-1)*50;
            $history=preg_match('/\A[a-f0-9]{64}\z/D',$id)===1;
            $catalog=null;
            if ($history) {
                $sql=$wpdb->prepare("SELECT t.identity,t.observed_at,t.payload,
                    CAST(JSON_VALUE(t.payload,'$.display_price') AS SIGNED)-CAST(JSON_VALUE(p.payload,'$.display_price') AS SIGNED) price_delta,
                    CAST(JSON_VALUE(t.payload,'$.display_stock') AS SIGNED)-CAST(JSON_VALUE(p.payload,'$.display_stock') AS SIGNED) stock_delta
                    FROM `$table` t LEFT JOIN `$table` p ON p.identity=t.identity AND p.observed_at=(
                        SELECT MAX(h.observed_at) FROM `$table` h WHERE h.identity=t.identity AND h.observed_at<t.observed_at)
                    WHERE t.identity=%s ORDER BY t.observed_at DESC LIMIT 51 OFFSET %d",$id,$offset);
                $rows=$wpdb->get_results($sql,ARRAY_A);
                echo '<p><a class="button" href="'.esc_url(add_query_arg(array_merge($context,['page'=>self::SLUG,'bk_page'=>max(1,min(2000,(int)(self::param('bk_return_page')?:$page)))]),admin_url('admin.php'))).'">Volver al catálogo</a>';
                if (is_array($rows) && $rows) echo ' <a class="button" href="'.esc_url(add_query_arg(self::sharedFilters($f),ObservedMarketEvidence::url($id))).'">Abrir expediente actual</a> <a class="button" href="'.esc_url(add_query_arg(array_merge($context,['page'=>self::SLUG,'bk_simulation'=>$id]),admin_url('admin.php'))).'">Simular rentabilidad</a>';
                echo '</p>';
            } else {
                self::filterForm($f);
                $catalog=self::browsePage($f,$page);
                $rows=$catalog['rows'];
                $page=$catalog['page'];
                $context['bk_page']=$page;
            }
            echo '<p>Las diferencias son valores mostrados, no margen ni rentabilidad. Variaciones frente a la observación inmediatamente anterior; sin comparación cuando falta un valor.</p>';
            if (!is_array($rows) || $wpdb->last_error!=='') throw new \RuntimeException('Read');
            $more=$catalog!==null?$catalog['page']<$catalog['pages']:count($rows)>50;$rows=array_slice($rows,0,50);
            $catalogStatus='';
            if (!$history && $catalog!==null) {
                $fmt=static fn(int $n): string=>number_format($n,0,',','.');
                $catalogStatus='Mostrando '.$fmt($catalog['total']===0?0:($catalog['page']-1)*50+1).'–'.$fmt(min($catalog['total'],$catalog['page']*50))
                    .' de '.$fmt($catalog['total']).' productos · Página '.$fmt($catalog['page']).' de '.$fmt($catalog['pages']);
            }
            echo '<div class="bk-section-heading"><h2>'.($history?'Historial del producto':'Últimas observaciones por producto').'</h2>';
            if (!$history) {
                echo '<nav class="bk-view-toggle" aria-label="Vista del catálogo">';
                foreach (['table'=>'Tabla','cards'=>'Tarjetas'] as $mode=>$label) {
                    echo '<a class="button"'.($f['bk_view']===$mode?' aria-current="page"':'').' href="'.esc_url(add_query_arg(array_merge($f,['page'=>self::SLUG,'bk_view'=>$mode,'bk_page'=>$page]),admin_url('admin.php'))).'">'.esc_html($label).'</a>';
                }
                echo '</nav>';
            }
            echo '</div>';
            if ($catalogStatus!=='') echo '<p class="bk-muted">'.esc_html($catalogStatus).'</p>';
            if ($history && $rows) {
                $historyLatest=$rows[0];
                $v=json_decode($historyLatest['payload'],true,12,JSON_THROW_ON_ERROR);
                $spread=$v['display_price']===null||$v['suggested_price']===null?null:$v['suggested_price']-$v['display_price'];
                echo '<section class="bk-card bk-history-product-summary"><h3>'.esc_html($v['title']).'</h3>';
                echo '<p class="bk-muted">'.esc_html('ID '.$v['external_id'].' · SKU '.$v['sku'].' · '.$v['store']).'</p>';
                echo '<p>Categoría: '.esc_html(($v['category']??'')===''?'Sin categoría registrada':$v['category']).' · Bodega: '.esc_html($v['warehouse']).'</p>';
                echo AdminCharts::kpis([
                    ['label'=>'Precio mostrado','value'=>self::number($v['display_price'])],
                    ['label'=>'Precio sugerido','value'=>self::number($v['suggested_price'])],
                    ['label'=>'Diferencia sugerido − mostrado','value'=>$spread===null?'Sin dato':self::number($spread)],
                    ['label'=>'Stock mostrado','value'=>self::number($v['display_stock'])],
                    ['label'=>'Última captura','value'=>self::localTime($historyLatest['observed_at'])],
                ]);
                echo '</section>';
            }
            if (!$history && $f['bk_view']==='cards') {
                self::renderCards($rows,array_merge($context,['bk_return_page'=>$page,'bk_page'=>1]),
                    is_array($catalog['media']['products']??null)?$catalog['media']['products']:[]);
            } else {
            echo '<div class="bk-scroll"><table class="widefat striped"><caption class="screen-reader-text">'.esc_html($history?'Historial del producto':'Últimas observaciones por producto').'</caption><thead><tr><th scope="col">Producto / ID / SKU</th><th scope="col">Tienda / categoría / bodega</th><th scope="col">Precio mostrado</th><th scope="col">Precio sugerido</th><th scope="col">Stock mostrado</th><th scope="col">Diferencia sugerido − mostrado</th><th scope="col">Variación precio / stock</th><th scope="col">Captura Colombia (UTC−5)</th><th scope="col">Historial</th></tr></thead><tbody>';
            foreach ($rows as $r) {
                $v=json_decode($r['payload'],true,12,JSON_THROW_ON_ERROR);
                echo '<tr><td><strong>'.esc_html($v['title']).'</strong><br>'.esc_html($v['external_id'].' / '.$v['sku']).'</td><td>'.esc_html($v['store'].' / '.$v['category'].' / '.$v['warehouse']).'</td>';
                foreach (['display_price','suggested_price','display_stock'] as $field) echo '<td>'.esc_html(self::number($v[$field])).'</td>';
                $spread=$v['display_price']===null||$v['suggested_price']===null?null:$v['suggested_price']-$v['display_price'];
                echo '<td>'.esc_html(self::number($spread)).'</td><td>'.esc_html(self::number($r['price_delta']??null,true)).' / '.esc_html(self::number($r['stock_delta']??null,true)).'</td>';
                echo '<td title="'.esc_attr($r['observed_at']).'">'.esc_html(self::localTime($r['observed_at'])).'</td><td><a href="'.esc_url(add_query_arg(array_merge($context,['page'=>self::SLUG,'bk_history'=>$r['identity'],'bk_return_page'=>$history?max(1,min(2000,(int)(self::param('bk_return_page')?:1))):$page,'bk_page'=>1]),admin_url('admin.php'))).'">Ver historial</a>';
                if (!$history) echo '<br><a href="'.esc_url(add_query_arg(self::sharedFilters($f),ObservedMarketEvidence::url($r['identity']))).'">Abrir expediente</a> · <a href="'.esc_url(add_query_arg(array_merge($context,['page'=>self::SLUG,'bk_simulation'=>$r['identity']]),admin_url('admin.php'))).'">Simular rentabilidad</a>';
                echo '</td></tr>';
            }
            if (!$rows) echo '<tr><td colspan="9">Sin observaciones para estos filtros.</td></tr>';
            echo '</tbody></table></div>';
            }
            echo '<p class="bk-pagination">';
            foreach (['Anterior'=>$page>1?$page-1:null,'Siguiente'=>($catalog!==null?$more:($more&&$page<2000))?$page+1:null] as $label=>$n) {
                if ($n!==null) echo '<a class="button" href="'.esc_url(add_query_arg(array_merge($f,['page'=>self::SLUG,'bk_page'=>$n,'bk_history'=>$history?$id:'','bk_return_page'=>$history?max(1,min(2000,(int)(self::param('bk_return_page')?:1))):'']),admin_url('admin.php'))).'">'.esc_html($label).'</a> ';
            }
            echo esc_html($catalogStatus!==''?$catalogStatus:'Página '.(string)$page).'</p>';
        } catch (\Throwable) { echo '<p role="status">Archivo de catálogo no disponible.</p>'; }
        finally { $wpdb->suppress_errors($prior); echo '</div>'; }
    }
}
