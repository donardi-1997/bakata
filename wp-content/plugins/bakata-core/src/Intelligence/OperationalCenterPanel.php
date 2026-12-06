<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

final class OperationalCenterPanel
{
    private const SLUG='bakata-operational-center';
    private const LOAD='bakata_operational_center_load';
    private const CLEAR='bakata_operational_center_clear';
    public static function register(): void {
        add_action('admin_menu',[self::class,'menu'],27);
        add_action('admin_post_'.self::LOAD,[self::class,'upload']);
        add_action('admin_post_'.self::CLEAR,[self::class,'clear']);
    }
    public static function menu(): void {
        add_submenu_page(AdminPanel::SLUG,'Centro operativo','Centro operativo',AdminPanel::CAPABILITY,self::SLUG,[self::class,'render']);
    }
    private static function guard(): void {
        if (!current_user_can(AdminPanel::CAPABILITY)) wp_die('Acceso no autorizado.','',['response'=>403]);
    }
    private static function post(string $action): void {
        self::guard();
        if (($_SERVER['REQUEST_METHOD']??'')!=='POST') wp_die('Método no permitido.','',['response'=>405]);
        check_admin_referer($action,'bk_operational_nonce');
        if (OperationalPublishedView::enabled()) wp_die('Modo automático activo.','',['response'=>409]);
    }
    private static function key(): string { return 'bk_operational_center_'.get_current_user_id(); }
    private static function redirect(string $notice): void {
        wp_safe_redirect(add_query_arg(['page'=>self::SLUG,'bk_operational_notice'=>$notice],admin_url('admin.php'))); exit;
    }
    private static function param(string $k): string { return isset($_GET[$k])&&is_string($_GET[$k])?sanitize_text_field(wp_unslash($_GET[$k])):''; }
    private static function money(?string $v): string { return esc_html(CommercialCenterSnapshot::money($v)); }
    public static function upload(): void {
        self::post(self::LOAD);
        try {
            $f=$_FILES['snapshot']??null;
            if (!is_array($f)||($f['error']??null)!==UPLOAD_ERR_OK||!is_string($f['tmp_name']??null)||!is_uploaded_file($f['tmp_name'])||!is_int($f['size']??null)||$f['size']>OperationalCenterSnapshot::MAX_BYTES) throw new \InvalidArgumentException();
            $raw=file_get_contents($f['tmp_name'],false,null,0,OperationalCenterSnapshot::MAX_BYTES+1);
            if (!is_string($raw)) throw new \InvalidArgumentException();
            OperationalCenterSnapshot::decode($raw);
            set_transient(self::key(),$raw,15*MINUTE_IN_SECONDS);
            if (get_transient(self::key())!==$raw) throw new \RuntimeException();
        } catch (\Throwable $e) { self::redirect('invalid'); }
        self::redirect('loaded');
    }
    public static function clear(): void { self::post(self::CLEAR); delete_transient(self::key()); self::redirect('cleared'); }
    public static function render(): void {
        self::guard(); $d=null; $auto=OperationalPublishedView::enabled();
        if ($auto) { $published=OperationalPublishedView::read(); $d=$published['data']; }
        else { $raw=get_transient(self::key()); if (is_string($raw)) try { $d=OperationalCenterSnapshot::decode($raw); } catch (\Throwable $e) { $d=null; } }
        echo '<div class="wrap bk-intel">'.AdminCharts::header('Centro operativo Bakatá','Solo revisión offline. No autoriza inversión, ejecución ni publicación. No es una conexión en vivo al ledger.');
        $notices=['loaded'=>'Vista operativa cargada.','invalid'=>'Archivo inválido o caché no disponible.','cleared'=>'Vista operativa eliminada.'];
        $notice=self::param('bk_operational_notice');
        if (isset($notices[$notice])) echo '<div class="notice notice-info" role="status"><p>'.esc_html($notices[$notice]).'</p></div>';
        if (!$auto) {
        echo '<form method="post" enctype="multipart/form-data" action="'.esc_url(admin_url('admin-post.php')).'"><input type="hidden" name="action" value="'.esc_attr(self::LOAD).'">';
        wp_nonce_field(self::LOAD,'bk_operational_nonce',false);
        echo '<label for="bk-operational-file">Exportación ICO JSON (máximo 256 KiB)</label> <input id="bk-operational-file" name="snapshot" type="file" accept=".json,application/json" required> ';
        submit_button('Cargar vista','primary','bk_operational_load',false);
        echo '</form><p>Vista individual de 15 minutos. No cargar datos personales ni secretos.</p>';
        } else {
            $messages=['fresh'=>'Vista automática actualizada.','missing'=>'Sin publicación automática disponible.','stale'=>'Publicación automática vencida.','invalid'=>'Publicación automática inválida.'];
            echo '<p><strong>'.esc_html($messages[$published['status']]).'</strong> ';
            if ($published['published_at']!==null) echo 'Última actualización UTC: '.esc_html(gmdate('Y-m-d H:i:s',$published['published_at']));
            echo ' · Refresca esta página para consultar la última publicación.</p>';
        }
        if ($d===null) { echo '<h2>Sin vista operativa cargada</h2></div>'; return; }
        if (!$auto) {
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'"><input type="hidden" name="action" value="'.esc_attr(self::CLEAR).'">';
        wp_nonce_field(self::CLEAR,'bk_operational_nonce',false);
        submit_button('Eliminar vista','secondary','bk_operational_clear',false);
        echo '</form>';
        }
        echo '<h2>Presupuesto experimental</h2><p>Revisión UTC: '.esc_html($d['as_of']).' · Archivo: '.esc_html($d['archive_ref']).' · Revisión #'.esc_html((string)$d['revision']).'</p>';
        if ($d['as_of']!==gmdate('Y-m-d')) echo '<p><strong>Instantánea de otra fecha UTC. No utilizar para aprobar operaciones.</strong></p>';
        $b=$d['budget'];
        $labels=['review-only-unbudgeted'=>'Sin presupuesto configurado','budget-review-ready'=>'Presupuesto para revisión','frozen-for-review'=>'Presupuesto congelado'];
        echo '<p>'.AdminCharts::badge($labels[$b['status']],$b['status']==='frozen-for-review'?'error':($b['status']==='review-only-unbudgeted'?'muted':'primary')).' · Incidentes: '.esc_html((string)$b['breach_count']).'</p>';
        echo AdminCharts::kpis([
            ['label'=>'Gasto directo disponible','value'=>CommercialCenterSnapshot::money($b['available_spend_minor']),'hint'=>'Según instantánea del presupuesto','tone'=>$b['status']==='frozen-for-review'?'warning':'primary'],
            ['label'=>'Capacidad de pérdida restante','value'=>CommercialCenterSnapshot::money($b['available_loss_minor']),'hint'=>'Límite modelado, no saldo bancario'],
            ['label'=>'Incidentes de presupuesto','value'=>(string)$b['breach_count'],'hint'=>'Registrados en la instantánea','tone'=>$b['breach_count']>0?'error':'muted'],
        ]);
        echo '<p><a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-marketing-center')).'">Resultados de marketing</a> <a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-commercial-center')).'">Decisiones comerciales</a></p><div class="bk-scroll"><table class="widefat striped"><thead><tr><th>Concepto</th><th>Gasto directo</th><th>Capacidad de pérdida</th></tr></thead><tbody>';
        foreach (['Límite'=>['direct_cap_minor','loss_cap_minor'],'Reservado'=>['reserved_spend_minor','reserved_loss_minor'],'Consumido'=>['consumed_spend_minor','consumed_loss_minor'],'Disponible'=>['available_spend_minor','available_loss_minor'],'Déficit'=>['spend_deficit_minor','loss_deficit_minor']] as $label=>$keys) {
            echo '<tr><th scope="row">'.esc_html($label).'</th><td>'.self::money($b[$keys[0]]).'</td><td>'.self::money($b[$keys[1]]).'</td></tr>';
        }
        echo '</tbody></table></div><p>La capacidad de pérdida es un límite de riesgo modelado, no dinero disponible en una cuenta.</p><h2>Seguimiento comercial</h2>';
        $counts=array_fill_keys(array_keys(OperationalCenterSnapshot::STATES),0);
        foreach ($d['rows'] as $r) ++$counts[$r['state']];
        echo '<p>';
        foreach ($counts as $k=>$n) if ($n>0) echo esc_html(OperationalCenterSnapshot::STATES[$k].': '.$n).' · ';
        echo 'Total: '.esc_html((string)count($d['rows'])).'</p>';
        $steps=[];
        foreach (OperationalCenterSnapshot::STATES as $k=>$label) {
            $steps[]=['label'=>$label,'detail'=>$counts[$k].' producto'.($counts[$k]===1?'':'s'),'state'=>$counts[$k]>0?'ok':'pending'];
        }
        echo '<section class="bk-card">'.AdminCharts::flow('Ciclo de vida de producto (productos por etapa)',$steps).'</section>';
        $spend=[];
        if ($b['status']!=='review-only-unbudgeted') {
            foreach ([['Reservado','reserved_spend_minor','accent'],['Consumido','consumed_spend_minor','warning'],
                      ['Disponible','available_spend_minor','success'],['Déficit','spend_deficit_minor','error']] as [$label,$key,$tone]) {
                $value=(int)$b[$key];
                $spend[]=['label'=>$label,'value'=>$value,'display'=>AdminCharts::money($value),'tone'=>$tone];
            }
        }
        echo '<div class="bk-grid"><section class="bk-card">'.AdminCharts::bars('Productos por estado',array_values(array_map(
                static fn($k)=>['label'=>OperationalCenterSnapshot::STATES[$k],'value'=>$counts[$k],'tone'=>'primary'],
                array_keys(array_filter($counts))))).'</section>'
            .'<section class="bk-card">'.($spend===[]?'<h3>Gasto experimental</h3><p>Sin presupuesto configurado.</p>'
                :AdminCharts::bars('Gasto experimental directo',$spend,'Límite de riesgo modelado, no dinero en cuenta.')).'</section></div>';
        $state=self::param('bk_state'); if (!isset(OperationalCenterSnapshot::STATES[$state])) $state='';
        $q=substr(self::param('bk_q'),0,128);
        echo '<form method="get" action="'.esc_url(admin_url('admin.php')).'"><input type="hidden" name="page" value="'.esc_attr(self::SLUG).'"><label for="bk-operational-query">Producto</label> <input id="bk-operational-query" name="bk_q" maxlength="128" value="'.esc_attr($q).'"> <label for="bk-operational-state">Estado</label> <select id="bk-operational-state" name="bk_state"><option value="">Todos</option>';
        foreach (OperationalCenterSnapshot::STATES as $k=>$label) echo '<option value="'.esc_attr($k).'"'.selected($state,$k,false).'>'.esc_html($label).'</option>';
        echo '</select> '; submit_button('Filtrar','secondary','bk_operational_filter',false);
        echo '</form><div style="overflow-x:auto"><table id="bk-operational-products" class="widefat striped"><thead><tr><th>Producto / estado</th><th>Resultados</th><th>Próximo plan</th><th>Revisión y experimentos</th></tr></thead><tbody>';
        $rows=OperationalCenterSnapshot::filter($d['rows'],$state,$q);
        foreach ($rows as $r) {
            echo '<tr><td><strong>'.esc_html($r['product_ref']).'</strong><br>'.esc_html(OperationalCenterSnapshot::STATES[$r['state']]).'<br>Recomendación: '.esc_html(CommercialCenterSnapshot::ACTIONS[$r['recommendation']]).'<br>'.esc_html(CommercialCenterSnapshot::DEMAND[$r['demand']??'']??'Sin demanda revisada').'</td>';
            echo '<td>Conciliados: '.esc_html($r['completed'].' / '.$r['submitted']).'<br>Retenidos: '.esc_html($r['retained'].' / '.$r['orders']).'<br>Neto: '.self::money($r['net_minor']).'<br>Pérdidas brutas: '.self::money($r['gross_loss_minor']).'</td>';
            echo '<td>Pedidos: '.esc_html((string)($r['plan_orders']??'Sin datos')).'<br>Gasto: '.self::money($r['plan_spend_minor']).'<br>Pérdida modelada: '.self::money($r['plan_loss_minor']).'</td><td>Decisión: '.esc_html($r['decision_ref']??'Sin incorporar').'<br>'.esc_html($r['approval_current']?'Revisión vigente al exportar; verificar ledger':'Sin aprobación vigente al exportar').'<details><summary>Ver motivos y experimentos</summary><ul>';
            foreach ($r['flags'] as $flag) echo '<li><code>'.esc_html($flag).'</code></li>';
            echo '</ul>';
            foreach ($r['experiments'] as $x) {
                $outcome=['pending'=>$x['mature_on']<=$d['as_of']?'Conciliación pendiente':'En maduración','reviewed-sales'=>'Ventas revisadas','manual'=>'Conciliación manual'];
                echo '<p><strong>'.esc_html($x['experiment_ref']).'</strong> · '.esc_html($outcome[$x['outcome']]).'<br>Madurez: '.esc_html($x['mature_on']).' · '.esc_html($x['linked']?'Evidencia vinculada':'Sin evidencia vinculada').'<br>Neto: '.self::money($x['net_minor']);
                if ($x['reservation']!==null) echo '<br>Reserva original: '.self::money($x['reservation']['reserved_spend_minor']).' / '.self::money($x['reservation']['reserved_loss_minor']).'<br>Consumo: '.self::money($x['reservation']['consumed_spend_minor']).' / '.self::money($x['reservation']['consumed_loss_minor']);
                echo '<br>Baseline: <code>'.esc_html($x['baseline_sha256']).'</code></p>';
            }
            echo '</details></td></tr>';
        }
        if (!$rows) echo '<tr><td colspan="4">No hay productos para estos filtros.</td></tr>';
        echo '</tbody></table></div><details><summary>Referencias de integridad</summary>';
        foreach (['head_sha256','config_sha256','evaluation_sha256'] as $k) echo '<p>'.esc_html($k).': <code>'.esc_html($d[$k]).'</code></p>';
        echo '</details><p>Los hashes identifican la exportación de origen; no son firmas ni prueban autenticidad. Las decisiones se registran fuera de WordPress, contra el ledger actualizado.</p></div>';
    }
}
