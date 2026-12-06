<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Admin-initiated observations of the rendered Dropify table, not supplier quotes. */
final class VisibleCatalogPanel
{
    public const SLUG='bakata-visible-catalog';
    private const ACTION='bakata_visible_catalog_save';
    private const MAX_ROWS=100000;
    private const FIELDS=['external_id','sku','title','display_price','suggested_price','display_stock','category','warehouse','store'];
    public static function register(): void
    {
        add_action('admin_menu',[self::class,'menu'],20);
        add_action('wp_ajax_'.self::ACTION,[self::class,'save']);
    }
    public static function menu(): void
    {
        add_submenu_page(AdminPanel::SLUG,'Catálogo Dropi','Catálogo Dropi',AdminPanel::CAPABILITY,self::SLUG,[self::class,'render']);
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
    public static function render(): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) wp_die('Acceso no autorizado.','',['response'=>403]);
        global $wpdb;
        echo '<div class="wrap bk-intel">'.AdminCharts::header('Catálogo Dropi','Archivo persistente de productos visibles. No publica ni modifica precios o stock de WooCommerce.');
        echo '<p><a class="button button-primary" href="'.esc_url(admin_url('admin.php?page=dropi-products')).'">Abrir catálogo Dropify</a> <a class="button" href="'.esc_url(admin_url('admin.php?page='.self::SLUG)).'">Actualizar vista local</a></p>';
        echo '<p>En una página ya visible de Dropify, pulsa «Guardar / actualizar precios y stock visibles». Las nuevas observaciones se conservan sin borrar el historial. No hay paginación automática ni consultas adicionales por el botón.</p>';
        echo '<p>Precios y stock mostrados, no costo final, margen, moneda certificada ni disponibilidad garantizada.</p>';
        $prior=$wpdb->suppress_errors(true);
        try {
            $table=self::table();
            if (!self::exists($table)) { echo '<section class="bk-card"><h2>Sin observaciones en este panel</h2><p>El primer guardado crea el archivo persistente.</p></section>'; return; }
            $counts=$wpdb->get_row("SELECT COUNT(*) observations,COUNT(DISTINCT identity) products,MAX(observed_at) latest FROM `$table`",ARRAY_A);
            if (!is_array($counts)) throw new \RuntimeException('Read');
            echo '<section class="bk-card"><strong>Productos:</strong> '.esc_html((string)$counts['products']).' · <strong>Observaciones:</strong> '.esc_html((string)$counts['observations']).' · <strong>Última captura UTC:</strong> '.esc_html((string)($counts['latest']??'—')).'</section>';
            $id=self::param('bk_history');
            $page=max(1,min(2000,(int)self::param('bk_page')));
            $offset=($page-1)*50;
            $history=preg_match('/\A[a-f0-9]{64}\z/D',$id)===1;
            if ($history) {
                $sql=$wpdb->prepare("SELECT identity,observed_at,payload FROM `$table` WHERE identity=%s ORDER BY observed_at DESC LIMIT 51 OFFSET %d",$id,$offset);
            } else {
                $sql=$wpdb->prepare("SELECT t.identity,t.observed_at,t.payload FROM `$table` t JOIN (SELECT identity,MAX(observed_at) latest_at FROM `$table` GROUP BY identity) l ON l.identity=t.identity AND l.latest_at=t.observed_at ORDER BY t.observed_at DESC,t.identity LIMIT 51 OFFSET %d",$offset);
            }
            $rows=$wpdb->get_results($sql,ARRAY_A);
            if (!is_array($rows) || $wpdb->last_error!=='') throw new \RuntimeException('Read');
            $more=count($rows)>50;$rows=array_slice($rows,0,50);
            echo '<h2>'.($history?'Historial del producto':'Últimas observaciones por producto').'</h2><div style="overflow-x:auto"><table class="widefat striped"><thead><tr><th>Producto / ID / SKU</th><th>Tienda / categoría / bodega</th><th>Precio mostrado</th><th>Precio sugerido</th><th>Stock mostrado</th><th>Captura UTC</th><th>Historial</th></tr></thead><tbody>';
            foreach ($rows as $r) {
                $v=json_decode($r['payload'],true,12,JSON_THROW_ON_ERROR);
                echo '<tr><td><strong>'.esc_html($v['title']).'</strong><br>'.esc_html($v['external_id'].' / '.$v['sku']).'</td><td>'.esc_html($v['store'].' / '.$v['category'].' / '.$v['warehouse']).'</td>';
                foreach (['display_price','suggested_price','display_stock'] as $f) echo '<td>'.esc_html($v[$f]===null?'Desconocido':(string)$v[$f]).'</td>';
                echo '<td>'.esc_html($r['observed_at']).'</td><td><a href="'.esc_url(add_query_arg(['page'=>self::SLUG,'bk_history'=>$r['identity']],admin_url('admin.php'))).'">Ver historial</a></td></tr>';
            }
            if (!$rows) echo '<tr><td colspan="7">Sin observaciones.</td></tr>';
            echo '</tbody></table></div><p>';
            foreach (['Anterior'=>$page>1?$page-1:null,'Siguiente'=>$more&&$page<2000?$page+1:null] as $label=>$n) {
                if ($n!==null) echo '<a class="button" href="'.esc_url(add_query_arg(['page'=>self::SLUG,'bk_page'=>$n,'bk_history'=>$history?$id:''],admin_url('admin.php'))).'">'.esc_html($label).'</a> ';
            }
            echo 'Página '.esc_html((string)$page).'</p>';
        } catch (\Throwable) { echo '<p role="status">Archivo de catálogo no disponible.</p>'; }
        finally { $wpdb->suppress_errors($prior); echo '</div>'; }
    }
}
