<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

final class CommercialCenterPanel
{
    private const SLUG='bakata-commercial-center';
    private const LOAD='bakata_commercial_center_load';
    private const CLEAR='bakata_commercial_center_clear';
    public static function register(): void {
        add_action('admin_menu',[self::class,'menu'],26);
        add_action('admin_post_'.self::LOAD,[self::class,'upload']);
        add_action('admin_post_'.self::CLEAR,[self::class,'clear']);
    }
    public static function menu(): void {
        add_submenu_page(AdminPanel::SLUG,'Centro comercial','Centro comercial',AdminPanel::CAPABILITY,self::SLUG,[self::class,'render']);
    }
    private static function guard(): void {
        if (!current_user_can(AdminPanel::CAPABILITY)) { wp_die('Acceso no autorizado.','',['response'=>403]); }
    }
    private static function post(string $action): void {
        self::guard();
        if (($_SERVER['REQUEST_METHOD']??'')!=='POST') { wp_die('Método no permitido.','',['response'=>405]); }
        check_admin_referer($action,'bk_center_nonce');
    }
    private static function key(): string { return 'bk_commercial_center_'.get_current_user_id(); }
    private static function redirect(string $notice): void {
        wp_safe_redirect(add_query_arg(['page'=>self::SLUG,'bk_center_notice'=>$notice],admin_url('admin.php'))); exit;
    }
    private static function param(string $key): string {
        return isset($_GET[$key]) && is_string($_GET[$key])?sanitize_text_field(wp_unslash($_GET[$key])):'';
    }
    public static function upload(): void {
        self::post(self::LOAD);
        try {
            $f=$_FILES['snapshot']??null;
            if (!is_array($f) || ($f['error']??null)!==UPLOAD_ERR_OK || !is_string($f['tmp_name']??null)
                || !is_uploaded_file($f['tmp_name']) || !is_int($f['size']??null) || $f['size']>CommercialCenterSnapshot::MAX_BYTES) {
                throw new \InvalidArgumentException('Invalid upload.');
            }
            $raw=file_get_contents($f['tmp_name'],false,null,0,CommercialCenterSnapshot::MAX_BYTES+1);
            if (!is_string($raw)) { throw new \InvalidArgumentException('Invalid upload.'); }
            CommercialCenterSnapshot::decode($raw);
            set_transient(self::key(),$raw,15*MINUTE_IN_SECONDS);
            if (get_transient(self::key())!==$raw) { throw new \RuntimeException('Cache unavailable.'); }
        } catch (\Throwable $e) { self::redirect('invalid'); }
        self::redirect('loaded');
    }
    public static function clear(): void {
        self::post(self::CLEAR); delete_transient(self::key()); self::redirect('cleared');
    }
    private static function money(?string $v): string { return esc_html(CommercialCenterSnapshot::money($v)); }
    public static function render(): void {
        self::guard();
        $d=CommercialCenterIngest::snapshot(); $raw=get_transient(self::key());
        $persistent=$d!==null;
        if (!$persistent && is_string($raw)) { try { $d=CommercialCenterSnapshot::decode($raw); } catch (\Throwable $e) { $d=null; } }
        echo '<div class="wrap bk-intel">'.AdminCharts::header('Decisiones comerciales','Decisiones y portafolio de experimentos · revisión offline. No autoriza inversión, ejecución ni publicación. La evidencia no está autenticada; verificar antes de decidir.');
        $notices=['loaded'=>'Vista comercial cargada.','invalid'=>'Archivo inválido o caché no disponible.','cleared'=>'Vista comercial eliminada.'];
        $noticeTones=['loaded'=>'success','invalid'=>'error','cleared'=>'info'];
        $notice=self::param('bk_center_notice');
        if (isset($notices[$notice])) { echo AdminCharts::notice($noticeTones[$notice]??'info',$notices[$notice]); }
        echo '<details class="bk-card bk-collapsible" id="bk-commercial-source"'.($d===null||isset($notices[$notice])?' open':'').'><summary>Gestionar vista comercial</summary>';
        echo '<form method="post" enctype="multipart/form-data" action="'.esc_url(admin_url('admin-post.php')).'"><input type="hidden" name="action" value="'.esc_attr(self::LOAD).'">';
        wp_nonce_field(self::LOAD,'bk_center_nonce',false);
        echo '<label for="bk-center-file">Exportación JSON (máximo 256 KiB)</label> <input id="bk-center-file" name="snapshot" type="file" accept=".json,application/json" required> ';
        submit_button('Cargar vista','primary','bk_center_load',false);
        echo '</form><p>Vista temporal individual de 15 minutos. No cargar datos personales ni secretos.</p><p class="bk-muted">Flujo offline: genera la exportación comercial fuera de WordPress y cárgala aquí; la vista es temporal e individual, de 15 minutos.</p>';
        if ($d===null) { echo '</details>'.AdminCharts::emptyState('Sin vista comercial cargada','Genera la exportación comercial fuera de WordPress y cárgala en el formulario anterior; la vista es temporal e individual (15 minutos).').'</div>'; return; }
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'"><input type="hidden" name="action" value="'.esc_attr(self::CLEAR).'">';
        wp_nonce_field(self::CLEAR,'bk_center_nonce',false);
        submit_button('Eliminar vista','secondary','bk_center_clear',false);
        echo '</form></details>';
        echo $persistent
            ? '<p><strong>Fuente:</strong> exportación persistida recibida por endpoint interno firmado; la firma autentica el productor, no la revisión humana.</p>'
            : '<p><strong>Fuente:</strong> carga manual temporal; no está conectada a una fuente persistente.</p>';
        echo '<h2>Resumen comercial</h2><p>Fecha de revisión UTC: '.esc_html($d['as_of']).' · Referencia: '.esc_html($d['review_ref']).'</p>';
        echo '<p>Instantánea histórica; no confirma condiciones vigentes. Los recuentos cubren solo los productos cargados.</p>';
        if (($d['as_of']??null) !== gmdate('Y-m-d')) echo '<p><strong>Instantánea de otra fecha UTC. Verificar vigencia antes de decidir.</strong></p>';
        $actionTones=['suspend'=>'error','discard'=>'error','optimize'=>'warning','hold'=>'primary','scale'=>'success'];
        $link=static fn(array $filters):string=>add_query_arg(array_merge(['page'=>self::SLUG],$filters),admin_url('admin.php'));
        $conflicts=count(array_filter($d['rows'],static fn($r)=>$r['selection_conflict']));
        $queues=[['label'=>'Conflictos de revisión','value'=>$conflicts,'url'=>$link(['bk_conflict'=>'1']),'tone'=>$conflicts>0?'error':'muted','hint'=>'No proceder']];
        foreach (CommercialCenterSnapshot::ACTIONS as $key=>$label) {
            $queues[]=['label'=>$label,'value'=>$d['counts'][$key],'url'=>$link(['bk_action'=>$key]),'tone'=>$actionTones[$key]??'primary','hint'=>'Recomendación histórica'];
        }
        echo '<section class="bk-card"><h3>Colas de decisiones</h3><p class="bk-muted">Clasificación para revisión humana. Ningún atajo aprueba inversión, escalamiento ni cambios en WooCommerce.</p>'
            .AdminCharts::queueLinks('Colas de decisiones',$queues).'</section>';
        $actions=[];
        foreach (CommercialCenterSnapshot::ACTIONS as $key=>$label) { $actions[]=['label'=>$label,'value'=>(int)$d['counts'][$key],'tone'=>$actionTones[$key]??'primary']; }
        $budget=[];
        if ($d['portfolio']!==null) {
            $q=$d['portfolio'];
            foreach ([['Gasto directo asignado','direct_spend_minor','accent'],['Gasto restante','remaining_spend_minor','success'],
                      ['Pérdida máxima modelada','loss_minor','error'],['Capacidad de pérdida restante','remaining_loss_minor','warning']] as [$label,$key,$tone]) {
                $value=(int)$q[$key];
                $budget[]=['label'=>$label,'value'=>$value,'display'=>AdminCharts::money($value),'tone'=>$tone];
            }
        }
        echo '<details class="bk-card bk-collapsible"><summary>Distribución de recomendaciones</summary>'.AdminCharts::bars('Recomendaciones por acción',$actions).'</details>';
        echo '<h2>Portafolio experimental</h2>';
        if ($d['portfolio']===null) { echo '<p>Sin portafolio evaluado.</p>'; }
        else {
            $p=$d['portfolio'];
            echo '<p>Política: '.esc_html($p['policy_ref']).' · Seleccionados para revisión: '.esc_html((string)$p['selected_count']).'</p><section class="bk-card">'.AdminCharts::bars('Presupuesto experimental',$budget,'Montos modelados, no gasto real ni autorización. No es el presupuesto del ledger operativo.').'</section>';
        }
        $action=self::param('bk_action'); $query=substr(self::param('bk_q'),0,128);
        if (!isset(CommercialCenterSnapshot::ACTIONS[$action])) { $action=''; }
        $conflictOnly=self::param('bk_conflict')==='1';
        $rows=CommercialCenterSnapshot::filter($d['rows'],$action,$query);
        if ($conflictOnly) { $rows=array_values(array_filter($rows,static fn($r)=>$r['selection_conflict'])); }
        echo '<p class="bk-muted">Decisiones y Operaciones pueden corresponder a revisiones distintas. Las referencias permiten buscar, no certificar la vigencia.</p>';
        echo '<form class="bk-card bk-commerce-filters" method="get" action="'.esc_url(admin_url('admin.php')).'"><input type="hidden" name="page" value="'.esc_attr(self::SLUG).'"><div class="bk-filters"><label for="bk-center-query">Referencia de producto<input id="bk-center-query" name="bk_q" maxlength="128" value="'.esc_attr($query).'"></label><label for="bk-center-action">Recomendación<select id="bk-center-action" name="bk_action"><option value="">Todas</option>';
        foreach (CommercialCenterSnapshot::ACTIONS as $k=>$label) { echo '<option value="'.esc_attr($k).'"'.selected($action,$k,false).'>'.esc_html($label).'</option>'; }
        echo '</select></label><label for="bk-center-conflict">Conflictos<select id="bk-center-conflict" name="bk_conflict"><option value="">Todos</option><option value="1"'.selected($conflictOnly,true,false).'>Solo conflictos</option></select></label><div class="bk-product__actions">';
        submit_button('Filtrar','secondary','bk_center_filter',false);
        echo ' <a class="button" href="'.esc_url($link([])).'">Limpiar filtros</a> <a class="button" href="'.esc_url($link(['page'=>'bakata-operational-center','bk_q'=>$query])).'">Buscar en Operaciones</a></div></div></form><h2>Productos revisados</h2><p class="bk-muted">Mostrando '.esc_html((string)count($rows)).' de '.esc_html((string)count($d['rows'])).' productos cargados.</p><div class="bk-scroll"><table class="widefat striped"><thead><tr><th scope="col">Producto / acción</th><th scope="col">Experimentos</th><th scope="col">Demanda / precio</th><th scope="col">Plan próximo</th><th scope="col">Portafolio / evidencia</th></tr></thead><tbody>';
        foreach ($rows as $r) {
            echo '<tr><td><strong>'.esc_html($r['product_ref']).'</strong><br>'.AdminCharts::badge(CommercialCenterSnapshot::ACTIONS[$r['action']],$actionTones[$r['action']]??'primary').' · para revisión<p class="bk-commerce-search"><a href="'.esc_url($link(['page'=>'bakata-operational-center','bk_q'=>$r['product_ref']])).'">Buscar seguimiento</a></p></td><td>Completados: '.esc_html($r['completed'].' / '.$r['submitted']).'<br>Retenidos: '.esc_html($r['retained'].' / '.$r['orders']).'<br>Resultado: '.self::money($r['actual_net_minor']).'<br>Pérdidas brutas: '.self::money($r['gross_loss_minor']).'</td>';
            echo '<td>'.esc_html(CommercialCenterSnapshot::DEMAND[$r['demand']??'']??'Sin datos');
            if ($r['pricing']!==null) {
                $p=$r['pricing'];
                echo '<br>'.esc_html(CommercialCenterSnapshot::PRICE[$p['status']]).'<br>Comparable: '.self::money($p['sample_min_minor']).' – '.self::money($p['sample_max_minor']).'<br>Mínimo viable: '.self::money($p['minimum_minor']).'<br>'.esc_html($p['proposed_compatible']?'Precio propuesto compatible':'Precio propuesto no compatible');
            } else { echo '<br>Sin comparación de precios'; }
            echo '</td><td>Pedidos: '.esc_html((string)($r['plan_orders']??'Sin datos')).'<br>Precio: '.self::money($r['plan_price_minor']).'<br>Gasto directo: '.self::money($r['plan_spend_minor']).'<br>Pérdida modelada: '.self::money($r['plan_loss_minor']).'<br>Escenario base: '.self::money($r['base_net_floor_minor']).'<br>Adverso: '.self::money($r['stress_net_floor_minor']).'</td>';
            echo '<td>'.esc_html(CommercialCenterSnapshot::PORTFOLIO[$r['portfolio_status']]);
            if ($r['selection_conflict']) { echo '<p class="bk-review-warning"><strong>Conflicto de revisión: no proceder.</strong></p>'; }
            echo '<details><summary>Ver motivos</summary><p>Política: '.esc_html($r['policy_ref']).'</p><ul>';
            foreach (array_merge($r['flags'],$r['portfolio_reasons']) as $reason) { echo '<li><code>'.esc_html($reason).'</code></li>'; }
            echo '</ul></details></td></tr>';
        }
        if (!$rows) { echo '<tr><td colspan="5">No hay productos para estos filtros.</td></tr>'; }
        echo '</tbody></table></div><p>Los resultados previstos no son ventas ni garantías; las cifras de escenarios se redondean hacia abajo al centavo. La selección presupuestaria no anula restricciones comerciales.</p></div>';
    }
}
