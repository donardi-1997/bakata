<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Admin-initiated observations of the rendered Dropify table, not supplier quotes. */
final class VisibleCatalogPanel
{
    public const SLUG='bakata-visible-catalog';
    public const CAPTURE_SLUG='bakata-catalog-capture';
    private const CATALOG_REFERENCE=9999;
    private const ACTION='bakata_visible_catalog_save';
    private const MAX_ROWS=100000;
    private const FIELDS=['external_id','sku','title','display_price','suggested_price','display_stock','category','warehouse','store'];
    public static function register(): void
    {
        add_action('admin_menu',[self::class,'menu'],20);
        add_action('wp_ajax_'.self::ACTION,[self::class,'save']);
        add_action('admin_post_bakata_catalog_census_request',[self::class,'submitCensusRequest']);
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
        if (!is_array($data) || count($data)!==3 || ($data['schema']??null)!=='bakata-dropify-visible-v1'
            || !is_string($data['captured_at']??null) || !is_array($data['rows']??null)
            || !array_is_list($data['rows']) || count($data['rows'])<1 || count($data['rows'])>100) throw new \InvalidArgumentException('Schema');
        $at=$data['captured_at'];
        if (!preg_match('/\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z\z/D',$at)) throw new \InvalidArgumentException('Time');
        $dt=\DateTimeImmutable::createFromFormat('!Y-m-d\TH:i:s.v\Z',$at,new \DateTimeZone('UTC'));
        if (!$dt || $dt->format('Y-m-d\TH:i:s.v\Z')!==$at || $dt->getTimestamp()>$now+300) throw new \InvalidArgumentException('Time');
        $seen=[];$out=[];
        foreach ($data['rows'] as $item) {
            if (!is_array($item) || count($item)!==count(self::FIELDS)) throw new \InvalidArgumentException('Fields');
            $row=[];
            foreach (self::FIELDS as $f) {
                $v=$item[$f]??null;
                if (!is_string($v) || strlen($v)>2048 || preg_match('/[\x00-\x1f\x7f]/u',$v)!==0 || preg_match('/\A.{0,512}\z/usD',$v)!==1) throw new \InvalidArgumentException('Field');
                $row[$f]=$v;
            }
            if (!preg_match('/\A[1-9][0-9]{0,29}\z/D',$row['external_id']) || trim($row['title'])==='' || trim($row['store'])==='') throw new \InvalidArgumentException('Identity');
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
    private const OBSERVED_ELIGIBLE='(observed_at >= %s AND observed_at <= %s AND stock IS NOT NULL AND stock > 0 AND price IS NOT NULL)';
    private static function observationBounds(int $now): array
    {
        return [gmdate('Y-m-d\TH:i:s',$now-86400).'.000Z',gmdate('Y-m-d\TH:i:s',$now).'.999Z'];
    }

    /** Owner-side summary of latest observations, independent of pagination and filters.
     * Internal application method; no public endpoint, external request or commercial write.
     * A missing ledger is unknown, not a verified zero. */
    public static function observedOverview(int $now): ?array
    {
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
            $sql="SET STATEMENT max_statement_time=1 FOR WITH latest AS (
                SELECT t.identity,t.observed_at,t.digest,t.payload FROM `$table` t
                JOIN (SELECT identity,MAX(observed_at) latest_at FROM `$table` GROUP BY identity) l
                ON l.identity=t.identity AND l.latest_at=t.observed_at
            ), vals AS (
                SELECT identity,observed_at,digest,
                    CAST(JSON_VALUE(payload,'$.display_stock') AS SIGNED) stock,
                    CAST(JSON_VALUE(payload,'$.display_price') AS SIGNED) price FROM latest
            ) SELECT COUNT(*) products,COALESCE(SUM(CASE WHEN $eligible THEN 1 ELSE 0 END),0) review,
                COALESCE(SUM(observed_at < %s),0) stale,COALESCE(SUM(observed_at > %s),0) future,
                COALESCE(SUM(stock=0),0) stock_zero,COALESCE(SUM(stock IS NULL OR stock<0),0) stock_unknown,
                COALESCE(SUM(price IS NULL),0) price_missing $extra FROM vals v";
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
        if (!current_user_can(AdminPanel::CAPABILITY)) throw new \RuntimeException('Access');
        global $wpdb;
        $prior=$wpdb->suppress_errors(true);
        try {
            $table=self::table();
            if (!self::exists($table)) {
                if ($wpdb->last_error!=='') throw new \RuntimeException('Read');
                return ['products'=>0,'observations'=>0,'latest'=>null];
            }
            $row=$wpdb->get_row("SELECT COUNT(*) observations,COUNT(DISTINCT identity) products,MAX(observed_at) latest FROM `$table`",ARRAY_A);
            if (!is_array($row) || $wpdb->last_error!=='') throw new \RuntimeException('Read');
            return ['products'=>(int)$row['products'],'observations'=>(int)$row['observations'],'latest'=>$row['latest']];
        } finally { $wpdb->suppress_errors($prior); }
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
    private static function filterForm(array $f): void
    {
        echo '<form method="get" action="'.esc_url(admin_url('admin.php')).'" class="bk-card"><input type="hidden" name="page" value="'.esc_attr(self::SLUG).'">';
        echo '<input type="hidden" name="bk_view" value="'.esc_attr($f['bk_view']).'">';
        foreach (['bk_q'=>'Nombre, ID o SKU','bk_category'=>'Categoría exacta','bk_warehouse'=>'Bodega exacta'] as $k=>$label) {
            echo '<label for="'.esc_attr($k).'">'.esc_html($label).'</label> <input id="'.esc_attr($k).'" name="'.esc_attr($k).'" maxlength="120" value="'.esc_attr($f[$k]).'"> ';
        }
        foreach (['bk_stock'=>[''=>'Todo el stock','positive'=>'Con stock','zero'=>'Sin stock','unknown'=>'Desconocido'],'bk_sort'=>self::SORTS] as $key=>$choices) {
            echo '<label for="'.esc_attr($key).'">'.esc_html($key==='bk_stock'?'Disponibilidad':'Orden').'</label> <select id="'.esc_attr($key).'" name="'.esc_attr($key).'">';
            foreach ($choices as $v=>$label) echo '<option value="'.esc_attr($v).'"'.selected($f[$key],$v,false).'>'.esc_html($label).'</option>';
            echo '</select> ';
        }
        submit_button('Aplicar filtros','primary','bk_filter',false);
        echo ' <a class="button" href="'.esc_url(add_query_arg(['page'=>self::SLUG,'bk_view'=>$f['bk_view']],admin_url('admin.php'))).'">Limpiar</a></form>';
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
    private static function renderCards(array $rows): void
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
            echo '<div class="bk-product__actions"><a class="button button-primary" href="'.esc_url(ObservedMarketEvidence::url($r['identity'])).'">Investigar producto</a>'
                .'<a class="button" href="'.esc_url(add_query_arg(['page'=>self::SLUG,'bk_history'=>$r['identity'],'bk_view'=>'cards'],admin_url('admin.php'))).'">Ver historial</a></div></article>';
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
            || !user_can($r['operator_id'],AdminPanel::CAPABILITY)) return null;
        return $r;
    }

    public static function submitCensusRequest(): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY) || ($_SERVER['REQUEST_METHOD']??'')!=='POST')
            wp_die('Acceso no autorizado.','',['response'=>403]);
        check_admin_referer('bakata_catalog_census_request');
        $mode=$_POST['bk_census_action']??null;
        if (!is_string($mode) || !in_array($mode,['start','pause'],true))
            wp_die('Solicitud inválida.','',['response'=>400]);
        global $wpdb;
        $lock='bk_census_request_'.substr(hash('sha256',DB_NAME.':'.$wpdb->options),0,40);
        if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,3)',$lock))!=='1')
            wp_die('Control de censo ocupado.','',['response'=>503]);
        try {
            // Do not replace a consumed or uncertain request. A new round needs
            // reconciliation and a fresh root policy; no budget reset from WP.
            wp_cache_delete(self::CENSUS_REQUEST,'options');
            wp_cache_delete(self::CENSUS_PAUSE,'options');
            wp_cache_delete('notoptions','options');
            $existing=get_option(self::CENSUS_REQUEST,false);
            if ($mode==='start' && $existing===false && get_option(self::CENSUS_PAUSE,false)===false) {
                $now=time();
                if (!add_option(self::CENSUS_REQUEST,['schema'=>'bakata-catalog-census-request-v1',
                    'request_id'=>'catalog-'.bin2hex(random_bytes(16)),'operator_id'=>get_current_user_id(),
                    'requested_at'=>$now,'expires_at'=>$now+604800],'',false))
                    throw new \RuntimeException('Request not confirmed');
            } elseif ($mode==='pause' && $existing!==false && get_option(self::CENSUS_PAUSE,false)===false) {
                if (!add_option(self::CENSUS_PAUSE,1,'',false)) throw new \RuntimeException('Pause not confirmed');
            }
        } catch (\Throwable) {
            wp_die('Solicitud no confirmada. Revisa el estado antes de repetir.','',['response'=>503]);
        } finally { $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$lock)); }
        wp_safe_redirect(admin_url('admin.php?page='.self::CAPTURE_SLUG),303);
        exit;
    }

    private static function renderCensusRequest(): void
    {
        $existing=get_option(self::CENSUS_REQUEST,false);
        $active=self::censusRequest(time());
        echo '<section class="bk-card"><h2>Lectura completa del catálogo</h2>';
        echo '<p>Lectura por lotes hasta la página final observada o los límites aprobados. No publica productos ni envía pedidos.</p>';
        if ($existing===false && get_option(self::CENSUS_PAUSE,false)===false) {
            $mode='start';$label='Leer todo el catálogo';
            echo '<p>La solicitud queda pendiente hasta la admisión del lector y una política operativa vigente.</p>';
        } elseif ($active!==null) {
            $mode='pause';$label='Pausar nuevas ventanas';
            echo '<p role="status">Solicitud registrada; la ejecución depende de la política y del lector operativo. No confirma que haya una lectura activa.</p>';
            echo '<p>Referencia: <code>'.esc_html($active['request_id']).'</code></p>';
        } else {
            echo '<p role="status">Solicitud pausada, vencida o no válida. Requiere conciliación del operador antes de otra lectura.</p></section>';
            return;
        }
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'">';
        wp_nonce_field('bakata_catalog_census_request');
        echo '<input type="hidden" name="action" value="bakata_catalog_census_request"><input type="hidden" name="bk_census_action" value="'.esc_attr($mode).'">';
        echo '<button type="submit" class="button button-primary">'.esc_html($label).'</button></form>';
        if ($mode==='pause') echo '<p>La pausa impide nuevas ventanas; no interrumpe una solicitud ya reservada. No reinicia el presupuesto.</p>';
        echo '</section>';
    }

    /** Separate the control request from the catalog's observation/history view. */
    public static function renderCapture(): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) wp_die('Acceso no autorizado.','',['response'=>403]);
        echo '<div class="wrap bk-intel">'.AdminCharts::header('Captura de productos','Control de lectura por lotes del catálogo Dropi. Los productos registrados no son productos publicados en la tienda.');
        echo '<p><a class="button" href="'.esc_url(admin_url('admin.php?page='.self::CAPTURE_SLUG)).'">Actualizar estado local</a> <a class="button" href="'.esc_url(admin_url('admin.php?page='.self::SLUG)).'">Ver catálogo registrado</a> <a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-dropi-connection')).'">Conexión Dropi</a></p>';
        echo '<section class="bk-card" id="bk-capture-progress"><h2>Catálogo registrado</h2>';
        try {
            $summary=self::summary();
            $products=$summary['products'];
            $reference=self::CATALOG_REFERENCE;
            $pct=number_format($products*100/$reference,2,',','.');
            echo AdminCharts::kpis([
                ['label'=>'Productos registrados','value'=>number_format($products,0,',','.'),'hint'=>'Identidades únicas en WordPress.','tone'=>'primary'],
                ['label'=>'Observaciones conservadas','value'=>number_format($summary['observations'],0,',','.'),'hint'=>'Incluye revisiones históricas.','tone'=>'primary'],
                ['label'=>'Referencia del catálogo','value'=>number_format($reference,0,',','.'),'hint'=>'Referencia informada por el operador; no total certificado.','tone'=>'muted'],
            ]);
            echo '<p><label for="bk-capture-reference-progress">Avance respecto a la referencia: '.esc_html($pct).'%</label> <progress id="bk-capture-reference-progress" value="'.esc_attr((string)min($products,$reference)).'" max="'.esc_attr((string)$reference).'">'.esc_html($pct).'%</progress></p>';
            echo '<p>Última observación (UTC): '.esc_html($summary['latest']??'Sin observaciones').'</p>';
            echo '<p class="bk-muted">Esta proporción no certifica cobertura, disponibilidad actual ni el avance de una corrida. El final del proveedor debe verificarse independientemente.</p>';
        } catch (\Throwable) {
            echo '<p role="status">No se pudo consultar el catálogo registrado. Progreso desconocido.</p>';
        }
        echo '</section><section class="bk-card" id="bk-capture-runtime"><h2>Estado del lector</h2><p role="status">Sin telemetría operativa verificada en esta vista.</p><p>Una solicitud de lectura no confirma que un trabajador esté activo. La política admitida del servidor determina el presupuesto, las páginas y la caducidad. No se reinicia una lectura incierta desde el navegador.</p></section>';
        self::renderCensusRequest();
        echo '</div>';
    }

    public static function render(): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) wp_die('Acceso no autorizado.','',['response'=>403]);
        global $wpdb;
        echo '<div class="wrap bk-intel">'.AdminCharts::header('Catálogo Dropi','Archivo persistente de productos visibles. No publica ni modifica precios o stock de WooCommerce.');
        echo '<p><a class="button button-primary" href="'.esc_url(admin_url('admin.php?page=dropi-products')).'">Abrir catálogo Dropify</a> <a class="button" href="'.esc_url(admin_url('admin.php?page='.self::SLUG)).'">Actualizar vista local</a> <a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-funnel')).'">Ver candidatos en el embudo</a></p>';
        echo '<p><a class="button" href="'.esc_url(admin_url('admin.php?page='.self::CAPTURE_SLUG)).'">Captura de productos</a> · Gestionar solicitudes de lectura y consultar progreso.</p>';
        echo '<p>En una página ya visible de Dropify, pulsa «Guardar / actualizar precios y stock visibles». Las nuevas observaciones se conservan sin borrar el historial. Ese guardado manual no hace consultas adicionales.</p>';
        echo '<p>Precios y stock mostrados, no costo final, margen, moneda certificada ni disponibilidad garantizada.</p>';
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
            $f=self::filters();
            $id=self::param('bk_history');
            $page=max(1,min(2000,(int)self::param('bk_page')));
            $offset=($page-1)*50;
            $history=preg_match('/\A[a-f0-9]{64}\z/D',$id)===1;
            if ($history) {
                $sql=$wpdb->prepare("SELECT t.identity,t.observed_at,t.payload,
                    CAST(JSON_VALUE(t.payload,'$.display_price') AS SIGNED)-CAST(JSON_VALUE(p.payload,'$.display_price') AS SIGNED) price_delta,
                    CAST(JSON_VALUE(t.payload,'$.display_stock') AS SIGNED)-CAST(JSON_VALUE(p.payload,'$.display_stock') AS SIGNED) stock_delta
                    FROM `$table` t LEFT JOIN `$table` p ON p.identity=t.identity AND p.observed_at=(
                        SELECT MAX(h.observed_at) FROM `$table` h WHERE h.identity=t.identity AND h.observed_at<t.observed_at)
                    WHERE t.identity=%s ORDER BY t.observed_at DESC LIMIT 51 OFFSET %d",$id,$offset);
                $rows=$wpdb->get_results($sql,ARRAY_A);
                echo '<p><a class="button" href="'.esc_url(add_query_arg(['page'=>self::SLUG,'bk_view'=>$f['bk_view']],admin_url('admin.php'))).'">Volver al catálogo</a>';
                if (is_array($rows) && $rows) echo ' <a class="button" href="'.esc_url(ObservedMarketEvidence::url($id)).'">Abrir expediente actual</a>';
                echo '</p>';
            } else {
                self::filterForm($f);
                $rows=self::browse($f,$page);
            }
            echo '<p>Las diferencias son valores mostrados, no margen ni rentabilidad. Variaciones frente a la observación inmediatamente anterior; sin comparación cuando falta un valor.</p>';
            if (!is_array($rows) || $wpdb->last_error!=='') throw new \RuntimeException('Read');
            $more=count($rows)>50;$rows=array_slice($rows,0,50);
            echo '<div class="bk-section-heading"><h2>'.($history?'Historial del producto':'Últimas observaciones por producto').'</h2>';
            if (!$history) {
                echo '<nav class="bk-view-toggle" aria-label="Vista del catálogo">';
                foreach (['table'=>'Tabla','cards'=>'Tarjetas'] as $mode=>$label) {
                    echo '<a class="button"'.($f['bk_view']===$mode?' aria-current="page"':'').' href="'.esc_url(add_query_arg(array_merge($f,['page'=>self::SLUG,'bk_view'=>$mode,'bk_page'=>$page]),admin_url('admin.php'))).'">'.esc_html($label).'</a>';
                }
                echo '</nav>';
            }
            echo '</div>';
            if (!$history && $f['bk_view']==='cards') {
                self::renderCards($rows);
            } else {
            echo '<div style="overflow-x:auto"><table class="widefat striped"><thead><tr><th>Producto / ID / SKU</th><th>Tienda / categoría / bodega</th><th>Precio mostrado</th><th>Precio sugerido</th><th>Stock mostrado</th><th>Diferencia sugerido − mostrado</th><th>Variación precio / stock</th><th>Captura Colombia (UTC−5)</th><th>Historial</th></tr></thead><tbody>';
            foreach ($rows as $r) {
                $v=json_decode($r['payload'],true,12,JSON_THROW_ON_ERROR);
                echo '<tr><td><strong>'.esc_html($v['title']).'</strong><br>'.esc_html($v['external_id'].' / '.$v['sku']).'</td><td>'.esc_html($v['store'].' / '.$v['category'].' / '.$v['warehouse']).'</td>';
                foreach (['display_price','suggested_price','display_stock'] as $field) echo '<td>'.esc_html(self::number($v[$field])).'</td>';
                $spread=$v['display_price']===null||$v['suggested_price']===null?null:$v['suggested_price']-$v['display_price'];
                echo '<td>'.esc_html(self::number($spread)).'</td><td>'.esc_html(self::number($r['price_delta']??null,true)).' / '.esc_html(self::number($r['stock_delta']??null,true)).'</td>';
                echo '<td title="'.esc_attr($r['observed_at']).'">'.esc_html(self::localTime($r['observed_at'])).'</td><td><a href="'.esc_url(add_query_arg(['page'=>self::SLUG,'bk_history'=>$r['identity']],admin_url('admin.php'))).'">Ver historial</a>';
                if (!$history) echo '<br><a href="'.esc_url(ObservedMarketEvidence::url($r['identity'])).'">Abrir expediente</a>';
                echo '</td></tr>';
            }
            if (!$rows) echo '<tr><td colspan="9">Sin observaciones para estos filtros.</td></tr>';
            echo '</tbody></table></div>';
            }
            echo '<p class="bk-pagination">';
            foreach (['Anterior'=>$page>1?$page-1:null,'Siguiente'=>$more&&$page<2000?$page+1:null] as $label=>$n) {
                if ($n!==null) echo '<a class="button" href="'.esc_url(add_query_arg(array_merge($f,['page'=>self::SLUG,'bk_page'=>$n,'bk_history'=>$history?$id:'']),admin_url('admin.php'))).'">'.esc_html($label).'</a> ';
            }
            echo 'Página '.esc_html((string)$page).'</p>';
        } catch (\Throwable) { echo '<p role="status">Archivo de catálogo no disponible.</p>'; }
        finally { $wpdb->suppress_errors($prior); echo '</div>'; }
    }
}
