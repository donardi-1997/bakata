<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

final class AlertDashboardPanel
{
    private const SLUG='bakata-alert-dashboard';
    private const LOAD='bakata_alert_dashboard_load';
    private const CLEAR='bakata_alert_dashboard_clear';

    public static function register(): void
    {
        add_action('admin_menu',[self::class,'menu'],25);
        add_action('admin_post_'.self::LOAD,[self::class,'upload']);
        add_action('admin_post_'.self::CLEAR,[self::class,'clear']);
    }
    public static function menu(): void
    {
        add_submenu_page(AdminPanel::SLUG,'Radar comercial','Radar comercial',AdminPanel::CAPABILITY,self::SLUG,[self::class,'render']);
    }
    private static function guard(): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) { wp_die('Acceso no autorizado.','',['response'=>403]); }
    }
    private static function post(string $action): void
    {
        self::guard();
        if (($_SERVER['REQUEST_METHOD']??'')!=='POST') { wp_die('Método no permitido.','',['response'=>405]); }
        check_admin_referer($action,'bk_alert_nonce');
        if (AlertDashboardPublishedView::enabled()) { wp_die('Modo automático activo.','',['response'=>409]); }
    }
    private static function key(): string { return 'bk_alert_view_'.get_current_user_id(); }
    private static function redirect(string $notice): void
    {
        wp_safe_redirect(add_query_arg(['page'=>self::SLUG,'bk_alert_notice'=>$notice],admin_url('admin.php')));
        exit;
    }
    private static function param(string $key): string
    {
        return isset($_GET[$key]) && is_string($_GET[$key])?sanitize_text_field(wp_unslash($_GET[$key])):'';
    }
    public static function upload(): void
    {
        self::post(self::LOAD);
        try {
            $f=$_FILES['snapshot']??null;
            if (!is_array($f) || ($f['error']??null)!==UPLOAD_ERR_OK || !is_string($f['tmp_name']??null)
                || !is_uploaded_file($f['tmp_name']) || !is_int($f['size']??null) || $f['size']>AlertDashboardSnapshot::MAX_BYTES) {
                throw new \InvalidArgumentException('Invalid upload.');
            }
            $raw=file_get_contents($f['tmp_name'],false,null,0,AlertDashboardSnapshot::MAX_BYTES+1);
            if (!is_string($raw)) { throw new \InvalidArgumentException('Invalid upload.'); }
            AlertDashboardSnapshot::decode($raw,time());
            set_transient(self::key(),$raw,15*MINUTE_IN_SECONDS);
            if (get_transient(self::key())!==$raw) { throw new \RuntimeException('Cache unavailable.'); }
        } catch (\Throwable $e) { self::redirect('invalid'); }
        self::redirect('loaded');
    }
    public static function clear(): void
    {
        self::post(self::CLEAR); delete_transient(self::key()); self::redirect('cleared');
    }
    private static function field(mixed $v): string { return $v===null?'Desconocido':(string)$v; }
    public static function render(): void
    {
        self::guard();
        $auto=AlertDashboardPublishedView::enabled();
        $published=$auto?AlertDashboardPublishedView::read():null;
        $data=$auto?$published['data']:null;
        if (!$auto) {
            $raw=get_transient(self::key());
            if (is_string($raw)) {
                try { $data=AlertDashboardSnapshot::decode($raw,time()); } catch (\Throwable $e) { $data=null; }
            }
        }
        echo '<div class="wrap bk-intel">'.AdminCharts::header('Alertas de mercado','Alertas históricas de precio, stock y calidad de captura. Independientes de los comparables de mercado. Solo lectura, sin notificaciones ni cambios comerciales.');
        if ($auto) {
            $messages=['fresh'=>'Proyección local actualizada.','missing'=>'Sin proyección local disponible.','stale'=>'Proyección local vencida.','invalid'=>'Proyección local inválida.'];
            echo '<p role="status"><strong>'.esc_html($messages[$published['status']]).'</strong>';
            if ($published['published_at']!==null) { echo ' · Publicado UTC: '.esc_html(gmdate('Y-m-d H:i:s',$published['published_at'])); }
            echo ' · Refresca para consultar la última publicación.</p>';
            if ($data===null) { echo AdminCharts::emptyState('Sin alertas publicadas','La fuente automática no tiene una proyección válida para mostrar.').'</div>'; return; }
        } else {
            $notices=['loaded'=>'Vista de alertas cargada.','invalid'=>'Archivo inválido o caché no disponible.','cleared'=>'Vista de alertas eliminada.'];
            $noticeTones=['loaded'=>'success','invalid'=>'error','cleared'=>'info'];
            $notice=self::param('bk_alert_notice');
            if (isset($notices[$notice])) { echo AdminCharts::notice($noticeTones[$notice]??'info',$notices[$notice]); }
            echo '<form method="post" enctype="multipart/form-data" action="'.esc_url(admin_url('admin-post.php')).'"><input type="hidden" name="action" value="'.esc_attr(self::LOAD).'">';
            wp_nonce_field(self::LOAD,'bk_alert_nonce',false);
            echo '<label for="bk-alert-file">Exportación JSON (máximo 256 KiB)</label> <input id="bk-alert-file" name="snapshot" type="file" accept=".json,application/json" required> ';
            submit_button('Cargar alertas','primary','bk_alert_load',false);
            echo '</form><p>Vista individual temporal de 15 minutos. No se autentica el origen del archivo.</p><p class="bk-muted">Flujo offline: genera la exportación de alertas fuera de WordPress y cárgala aquí; la vista es temporal e individual, de 15 minutos.</p>';
            if ($data===null) { echo AdminCharts::emptyState('Sin alertas cargadas','Genera la exportación de alertas fuera de WordPress y cárgala en el formulario anterior; la vista es temporal e individual (15 minutos).').'</div>'; return; }
            echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'"><input type="hidden" name="action" value="'.esc_attr(self::CLEAR).'">';
            wp_nonce_field(self::CLEAR,'bk_alert_nonce',false);
            submit_button('Eliminar vista','secondary','bk_alert_clear',false);
            echo '</form>';
        }
        echo '<h2>Resumen de esta página</h2><details class="bk-card bk-collapsible"><summary>Procedencia y umbral de la página archivada</summary><p>Archivo: '.esc_html($data['archive_ref']).' · Tienda: '.esc_html($data['store_id']).' · Exportado UTC: '.esc_html($data['exported_at']).' · Umbral: '.esc_html(number_format($data['price_threshold_bps']/100,2,',','.')).'%</p></details>';
        if (time()-strtotime($data['exported_at'])>86400) { echo AdminCharts::notice('warning','Exportación antigua: los estados pueden haber cambiado.'); }
        echo '<p>Total de esta página: <strong>'.esc_html((string)count($data['rows'])).'</strong>';
        foreach (AlertDashboardSnapshot::STATES as $state=>$label) { echo ' · '.esc_html($label).': <strong>'.esc_html((string)$data['counts'][$state]).'</strong>'; }
        echo '</p>';
        $stateTones=['open'=>'error','acknowledged'=>'warning','resolved'=>'success'];
        $priorityTones=['review-first'=>'error','review'=>'warning','informational'=>'muted'];
        $link=static fn(array $filters):string=>add_query_arg(array_merge(['page'=>self::SLUG],$filters),admin_url('admin.php'));
        $urgent=count(array_filter($data['rows'],static fn($r)=>$r['state']==='open' && $r['priority']==='review-first'));
        echo '<section class="bk-card"><h3>Colas de revisión</h3><p class="bk-muted">Atajos para filtrar la página archivada; no cambian el estado de las alertas.</p>'
            .AdminCharts::queueLinks('Colas de alertas',[
                ['label'=>'Abiertas prioritarias','value'=>$urgent,'url'=>$link(['bk_state'=>'open','bk_priority'=>'review-first']),'tone'=>$urgent>0?'error':'muted'],
                ['label'=>'Todas las abiertas','value'=>$data['counts']['open'],'url'=>$link(['bk_state'=>'open']),'tone'=>'warning'],
                ['label'=>'Reconocidas','value'=>$data['counts']['acknowledged'],'url'=>$link(['bk_state'=>'acknowledged']),'tone'=>'primary'],
                ['label'=>'Resueltas','value'=>$data['counts']['resolved'],'url'=>$link(['bk_state'=>'resolved']),'tone'=>'muted'],
            ]).'</section>';
        $states=[]; foreach (AlertDashboardSnapshot::STATES as $state=>$label) { $states[]=['label'=>$label,'value'=>$data['counts'][$state],'tone'=>$stateTones[$state]]; }
        $priorities=[];
        foreach (AlertDashboardSnapshot::PRIORITIES as $key=>$label) {
            $priorities[]=['label'=>$label,'value'=>count(array_filter($data['rows'],static fn($r)=>$r['priority']===$key)),'tone'=>$priorityTones[$key]];
        }
        echo '<div class="bk-grid"><section class="bk-card">'.AdminCharts::donut('Alertas por estado (esta página)',$states).'</section>'
            .'<section class="bk-card">'.AdminCharts::bars('Alertas por prioridad (esta página)',$priorities).'</section></div>';
        if ($data['next_after']!==null) {
            if ($auto) { echo AdminCharts::notice('warning','Cobertura parcial: la proyección automática solo incluye la primera página del archivo; los conteos no son totales.'); }
            else { echo '<p>Hay otra página de archivo. Cursor para exportación offline: <code>'.esc_html($data['next_after']).'</code></p>'; }
        }
        $state=self::param('bk_state'); $priority=self::param('bk_priority'); $query=substr(self::param('bk_q'),0,120);
        if (!isset(AlertDashboardSnapshot::STATES[$state])) { $state=''; }
        if (!isset(AlertDashboardSnapshot::PRIORITIES[$priority])) { $priority=''; }
        $rows=AlertDashboardSnapshot::filter($data['rows'],$state,$priority,$query);
        echo '<form class="bk-card bk-market-filters" method="get" action="'.esc_url(admin_url('admin.php')).'"><input type="hidden" name="page" value="'.esc_attr(self::SLUG).'"><div class="bk-filters">';
        echo '<label for="bk-alert-query">Producto, ID o SKU<input id="bk-alert-query" name="bk_q" maxlength="120" value="'.esc_attr($query).'"></label>';
        foreach (['bk_state'=>['Estado',AlertDashboardSnapshot::STATES,$state],'bk_priority'=>['Prioridad',AlertDashboardSnapshot::PRIORITIES,$priority]] as $name=>$v) {
            echo '<label for="'.esc_attr($name).'">'.esc_html($v[0]).'<select id="'.esc_attr($name).'" name="'.esc_attr($name).'"><option value="">Todas</option>';
            foreach ($v[1] as $k=>$label) { echo '<option value="'.esc_attr($k).'"'.selected($v[2],$k,false).'>'.esc_html($label).'</option>'; }
            echo '</select></label>';
        }
        echo '<div class="bk-product__actions">';
        submit_button('Filtrar alertas','secondary','bk_alert_filter',false);
        echo ' <a class="button" href="'.esc_url($link([])).'">Limpiar filtros</a></div></div></form><h2>Alertas observadas</h2><p class="bk-muted">Mostrando '.esc_html((string)count($rows)).' de '.esc_html((string)count($data['rows'])).' alertas de esta página.</p><div class="bk-scroll"><table class="widefat striped"><thead><tr><th scope="col">Producto</th><th scope="col">Señal</th><th scope="col">Prioridad</th><th scope="col">Estado archivado</th><th scope="col">Evidencia</th></tr></thead><tbody>';
        foreach ($rows as $r) {
            echo '<tr><td><strong>'.esc_html($r['title']).'</strong><br>ID: '.esc_html($r['external_id']).' · SKU: '.esc_html($r['sku']);
            if ($r['sku']!=='' && strlen($r['sku'])<=120) {
                echo '<p class="bk-market-search-links"><a href="'.esc_url($link(['page'=>'bakata-visible-catalog','bk_q'=>$r['sku']])).'">Buscar en catálogo</a> · <a href="'.esc_url($link(['page'=>'bakata-market','bk_q'=>$r['sku']])).'">Buscar comparables</a></p><p class="bk-muted">Búsqueda por SKU; no acredita identidad.</p>';
            }
            echo '</td><td>'.esc_html(AlertDashboardSnapshot::CODES[$r['code']]);
            if ($r['field']!==null) {
                $labels=['sku'=>'SKU','type'=>'Tipo','warehouse'=>'Bodega','base_price'=>'Precio base reportado','suggested_price'=>'Precio sugerido reportado','simple_stock'=>'Stock simple reportado'];
                echo '<br>'.esc_html($labels[$r['field']]).': '.esc_html(self::field($r['previous'])).' → '.esc_html(self::field($r['current']));
            }
            if ($r['change_pct']!==null) { echo '<br>'.esc_html($r['change_pct']).'%'; }
            echo '</td><td>'.AdminCharts::badge(AlertDashboardSnapshot::PRIORITIES[$r['priority']],$priorityTones[$r['priority']]).'</td><td>'.AdminCharts::badge(AlertDashboardSnapshot::STATES[$r['state']],$stateTones[$r['state']]).'</td>';
            echo '<td><details><summary>Ver procedencia</summary><p>Captura UTC: '.esc_html($r['captured_at']).'<br>Anterior: '.esc_html(self::field($r['previous_at'])).'<br>Primera detección: '.esc_html($r['first_seen']).'</p><p>ID: <code>'.esc_html($r['signal_id']).'</code><br>Alerta SHA-256: <code>'.esc_html($r['alert_sha256']).'</code><br>Último evento: <code>'.esc_html($r['latest_event_sha256']).'</code></p>';
            foreach (['current_pages'=>'Páginas actuales','previous_pages'=>'Páginas anteriores'] as $k=>$label) {
                echo '<p>'.esc_html($label).'</p><ul>';
                foreach ($r[$k] as $sha) { echo '<li><code>'.esc_html($sha).'</code></li>'; }
                echo '</ul>';
            }
            echo '</details></td></tr>';
        }
        if (!$rows) { echo '<tr><td colspan="5">No hay alertas para estos filtros.</td></tr>'; }
        echo '</tbody></table></div><p>Los recuentos corresponden solo a la página cargada. Resolver una alerta no certifica disponibilidad ni rentabilidad. Los precios reportados no son costos verificados.</p></div>';
    }
}
