<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

final class MarketingCenterPanel
{
    public const SLUG='bakata-marketing-center';
    public static function register():void {add_action('admin_menu',[self::class,'menu'],28);}
    public static function menu():void {
        add_submenu_page(AdminPanel::SLUG,'Centro de marketing','Centro de marketing',
            AdminPanel::CAPABILITY,self::SLUG,[self::class,'render']);
    }
    private static function money(int $v):string {return CommercialCenterSnapshot::money((string)$v);}
    private static function ratio(int $n,int $d,string $suffix='',int $factor=1):string {
        return $d===0?'Sin datos':number_format(($n/$d)*$factor,2,',','.').$suffix;
    }
    private static function cpa(int $spend,int $orders):string {
        return $orders===0?'Sin datos':'COP '.number_format(($spend/$orders)/100,2,',','.');
    }
    private static function cell(string $v):void {echo '<td>'.esc_html($v).'</td>';}
    private static function net(array $r):int {
        return $r['retained_revenue_minor']-$r['retained_cost_minor']-$r['failed_delivery_loss_minor']
            -$r['return_loss_minor']-$r['ad_spend_minor'];
    }
    /** Paid-only outcomes; nonpaid orders never enter CPA or ROAS denominators. */
    public static function paidSummary(array $variants):array {
        $out=['ad_spend_minor'=>0,'placed_orders'=>0,'retained_orders'=>0,'retained_revenue_minor'=>0];
        foreach($variants as $r) foreach($out as $key=>$value) $out[$key]+=$r[$key];
        return $out;
    }
    public static function reviewTone(string $action):string {
        return ['hold-review'=>'muted','optimize-review'=>'warning','suspend-review'=>'error','candidate-review'=>'primary'][$action]??'muted';
    }
    /** Exact filters on reviewed identifiers, preserving source order. */
    public static function filterVariants(array $rows,string $campaign,string $action):array {
        return array_values(array_filter($rows,static fn($r)=>($campaign===''||$r['campaign_ref']===$campaign)&&($action===''||$r['recommendation']===$action)));
    }
    /** A portfolio selection must identify the exact published evaluation, never just a product. */
    public static function matchesSelection(array $d,array $selection):bool {
        foreach (['product_ref'=>'bk_product','experiment_ref'=>'bk_experiment','evaluation_sha256'=>'bk_evaluation'] as $field=>$key) {
            $v=$selection[$key]??null;
            if (!is_string($v)||$v!==($d[$field]??null)) return false;
        }
        return true;
    }
    private static function selection(array $d):array {
        return ['bk_product'=>$d['product_ref'],'bk_experiment'=>$d['experiment_ref'],'bk_evaluation'=>$d['evaluation_sha256']];
    }
    private static function param(string $key):string {
        return isset($_GET[$key])&&is_string($_GET[$key])?sanitize_text_field(wp_unslash($_GET[$key])):'';
    }
    private static function table(array $rows,bool $variants,array $selection=[]):void {
        echo '<div class="bk-scroll"><table class="widefat striped"><caption class="screen-reader-text">'
            .($variants?'Creatividades':'Campañas').'</caption><thead><tr>';
        foreach(['Identificador','Impresiones / clics','CTR','CPC / CPM','Inversión','Pedidos / retenidos','CPA colocado / retenido',
                 'ROAS retenido','Contribución antes de fijos','Revisión'] as $h)
            echo '<th scope="col">'.esc_html($h).'</th>';
        echo '</tr></thead><tbody>';
        foreach($rows as $r){
            echo '<tr><th scope="row">'.esc_html($r['campaign_ref'].($variants?' / '.$r['variant_ref']:'')).'</th>';
            self::cell($r['impressions'].' / '.$r['link_clicks']);
            self::cell(self::ratio($r['link_clicks'],$r['impressions'],'%',100));
            self::cell(self::cpa($r['ad_spend_minor'],$r['link_clicks']).' / '.self::cpa($r['ad_spend_minor']*1000,$r['impressions']));
            self::cell(self::money($r['ad_spend_minor']));
            self::cell($r['placed_orders'].' / '.$r['retained_orders']);
            self::cell(self::cpa($r['ad_spend_minor'],$r['placed_orders']).' / '.self::cpa($r['ad_spend_minor'],$r['retained_orders']));
            self::cell(self::ratio($r['retained_revenue_minor'],$r['ad_spend_minor'],'x'));
            self::cell(self::money(self::net($r)));
            echo '<td>';
            if($variants){
                echo AdminCharts::badge(MarketingCenterSnapshot::ACTIONS[$r['recommendation']],self::reviewTone($r['recommendation']));
                echo '<details><summary>Motivos</summary><ul>';
                foreach($r['reasons'] as $reason) echo '<li><code>'.esc_html($reason).'</code></li>';
                echo '</ul></details>';
            }else {
                $args=array_merge(['page'=>self::SLUG,'bk_campaign'=>$r['campaign_ref']],$selection);
                echo '<a href="'.esc_url(add_query_arg($args,admin_url('admin.php'))).'#bk-marketing-variants">Ver creatividades</a>';
            }
            echo '</td></tr>';
        }
        if(!$rows) echo '<tr><td colspan="10">No hay creatividades para estos filtros.</td></tr>';
        echo '</tbody></table></div>';
    }
    public static function render():void {
        if(!current_user_can(AdminPanel::CAPABILITY)) wp_die('Acceso no autorizado.','',['response'=>403]);
        echo '<div class="wrap bk-intel">'.AdminCharts::header('Campañas y creatividades','Solo lectura. Evaluaciones históricas revisadas; no autorizan gasto, publicación ni escalamiento.');
        if(!MarketingPublishedView::enabled()){
            echo AdminCharts::emptyState('Publicación privada no habilitada','La publicación de marketing no está habilitada en esta instalación. No se muestran evaluaciones simuladas.');
            echo '<p>Para consultar candidatos reales, abre el <a href="'.esc_url(admin_url('admin.php?page=bakata-funnel')).'">embudo de inteligencia</a>.</p></div>';return;
        }
        $p=MarketingPublishedView::read();
        $labels=['fresh'=>'Publicación disponible','missing'=>'Sin publicación','stale'=>'Publicación vencida','invalid'=>'Publicación inválida'];
        echo '<p role="status">'.esc_html($labels[$p['status']]).'</p>';
        $d=$p['data'];
        if($d===null){echo AdminCharts::emptyState('Sin datos de marketing publicados','No hay una publicación de marketing disponible para mostrar.').'</div>';return;}
        $selection=self::selection($d);
        $requested=array_intersect_key($_GET,$selection);
        if ($requested!==[] && !self::matchesSelection($d,wp_unslash($requested))) {
            echo '<section class="bk-card"><h2>Experimento seleccionado no disponible</h2><p>La publicación vigente no coincide con la identidad y evaluación solicitadas. No se muestran resultados de otro experimento.</p><p><a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-marketing-portfolio')).'">Volver al portafolio</a> <a class="button" href="'.esc_url(admin_url('admin.php?page='.self::SLUG)).'">Consultar publicación vigente</a></p></section></div>';return;
        }
        echo '<p>Producto: <strong>'.esc_html($d['product_ref']).'</strong> · Experimento: '.esc_html($d['experiment_ref'])
            .' · Canal: '.esc_html($d['platform']).' · Revisión #'.esc_html((string)$d['ledger_revision']).'</p>';
        echo '<p>Ventana UTC: '.esc_html($d['start_utc'].' — '.$d['end_utc']).' · Madurez: '.esc_html($d['mature_on'])
            .' · Publicado UTC: '.esc_html(gmdate('Y-m-d H:i:s',$p['published_at'])).'</p>';
        echo '<div class="bk-section-heading"><h2>Resultado del experimento</h2>'.AdminCharts::badge(MarketingCenterSnapshot::ACTIONS[$d['recommendation']],self::reviewTone($d['recommendation'])).'</div>';
        $t=$d['totals'];$paid=self::paidSummary($d['variants']);
        echo AdminCharts::kpis([
            ['label'=>'Gasto publicitario','value'=>self::money($t['ad_spend_minor']),'hint'=>'Experimento revisado'],
            ['label'=>'Contribución total','value'=>self::money($t['contribution_minor']),'hint'=>'Incluye costos fijos','tone'=>$t['contribution_minor']<0?'error':'primary'],
            ['label'=>'CPA retenido','value'=>self::cpa($paid['ad_spend_minor'],$paid['retained_orders']),'hint'=>'Solo pedidos atribuidos a publicidad'],
            ['label'=>'ROAS retenido','value'=>self::ratio($paid['retained_revenue_minor'],$paid['ad_spend_minor'],'x'),'hint'=>'Solo ingresos atribuidos a publicidad'],
        ]);
        echo '<details class="bk-card bk-collapsible" id="bk-marketing-breakdown"><summary>Desglose de pedidos y costos del experimento</summary><div class="bk-grid"><section class="bk-card">'.AdminCharts::bars('Resultados de pedidos (todos los canales)',[
            ['label'=>'Retenidos','value'=>$t['retained_orders'],'tone'=>'primary'],
            ['label'=>'Fallidos o cancelados','value'=>$t['failed_delivery_orders'],'tone'=>'warning'],
            ['label'=>'Devueltos','value'=>$t['returned_orders'],'tone'=>'error'],
        ]).'</section><section class="bk-card">'.AdminCharts::bars('Costos del experimento',[
            ['label'=>'Publicidad','value'=>$t['ad_spend_minor'],'display'=>self::money($t['ad_spend_minor']),'tone'=>'accent'],
            ['label'=>'Costos de pedidos retenidos','value'=>$t['retained_cost_minor'],'display'=>self::money($t['retained_cost_minor'])],
            ['label'=>'Pérdida en entregas fallidas','value'=>$t['failed_delivery_loss_minor'],'display'=>self::money($t['failed_delivery_loss_minor']),'tone'=>'warning'],
            ['label'=>'Pérdida por devoluciones','value'=>$t['return_loss_minor'],'display'=>self::money($t['return_loss_minor']),'tone'=>'error'],
            ['label'=>'Costos fijos','value'=>$t['fixed_test_cost_minor'],'display'=>self::money($t['fixed_test_cost_minor']),'tone'=>'muted'],
        ]).'</section></div></details>';
        echo '<p><a class="button" href="'.esc_url(add_query_arg(['page'=>'bakata-marketing-portfolio','bk_q'=>$d['experiment_ref']],admin_url('admin.php'))).'">Buscar experimento en portafolio</a> <a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-operational-center')).'">Consultar presupuesto experimental</a></p><details class="bk-card"><summary>Ver métricas completas del experimento</summary>';
        echo '<table class="widefat striped"><tbody>';
        foreach(['Impresiones'=>(string)$t['impressions'],'Clics'=>(string)$t['link_clicks'],
                 'Conversiones reportadas (no ventas)'=>$t['reported_conversions']===null?'Sin datos':(string)$t['reported_conversions'],
                 'Gasto publicitario'=>self::money($t['ad_spend_minor']),
                 'Pedidos / retenidos'=>$t['placed_orders'].' / '.$t['retained_orders'],
                 'Fallidos o cancelados'=>(string)$t['failed_delivery_orders'],'Devueltos'=>(string)$t['returned_orders'],
                 'Ingresos retenidos'=>self::money($t['retained_revenue_minor']),'Costos fijos'=>self::money($t['fixed_test_cost_minor']),
                 'Contribución total'=>self::money($t['contribution_minor'])] as $k=>$v){
            echo '<tr><th scope="row">'.esc_html($k).'</th>';self::cell($v);echo '</tr>';
        }
        echo '</tbody></table><ul>';
        foreach($d['reasons'] as $reason) echo '<li><code>'.esc_html($reason).'</code></li>';
        echo '</ul></details><h2>Campañas y creatividades pagadas</h2><p>ROAS y CPA excluyen pedidos orgánicos, ambiguos y no atribuidos; la contribución por grupo no incluye costos fijos. Ratios redondeados solo para visualización.</p>';
        $groups=[];
        foreach($d['variants'] as $r){
            $key='c:'.$r['campaign_ref'];
            if(!isset($groups[$key])){
                $groups[$key]=['campaign_ref'=>$r['campaign_ref']];
                foreach(array_merge(MarketingCenterSnapshot::OUTCOMES,['ad_spend_minor','impressions','link_clicks']) as $k) $groups[$key][$k]=0;
            }
            foreach(array_merge(MarketingCenterSnapshot::OUTCOMES,['ad_spend_minor','impressions','link_clicks']) as $k) $groups[$key][$k]+=$r[$k];
        }
        self::table(array_values($groups),false,$selection);
        echo '<h3 id="bk-marketing-variants">Variantes</h3>';
        $campaign=self::param('bk_campaign');$action=self::param('bk_action');
        if(!isset($groups['c:'.$campaign])) $campaign='';
        if(!isset(MarketingCenterSnapshot::ACTIONS[$action])) $action='';
        $rows=self::filterVariants($d['variants'],$campaign,$action);
        echo '<form class="bk-card bk-marketing-filters" method="get" action="'.esc_url(admin_url('admin.php')).'"><input type="hidden" name="page" value="'.esc_attr(self::SLUG).'">';
        foreach ($selection as $key=>$value) echo '<input type="hidden" name="'.esc_attr($key).'" value="'.esc_attr($value).'">';
        echo '<div class="bk-filters"><label for="bk-marketing-campaign">Campaña<select name="bk_campaign" id="bk-marketing-campaign"><option value="">Todas</option>';
        foreach($groups as $group) echo '<option value="'.esc_attr($group['campaign_ref']).'"'.selected($campaign,$group['campaign_ref'],false).'>'.esc_html($group['campaign_ref']).'</option>';
        echo '</select></label><label for="bk-marketing-action">Recomendación<select name="bk_action" id="bk-marketing-action"><option value="">Todas</option>';
        foreach(MarketingCenterSnapshot::ACTIONS as $key=>$label) echo '<option value="'.esc_attr($key).'"'.selected($action,$key,false).'>'.esc_html($label).'</option>';
        echo '</select></label><div class="bk-product__actions">';submit_button('Filtrar creatividades','secondary','bk_marketing_filter',false);
        echo ' <a class="button" href="'.esc_url(add_query_arg(array_merge(['page'=>self::SLUG],$selection),admin_url('admin.php'))).'">Limpiar filtros</a></div></div></form><p class="bk-muted">Mostrando '.esc_html((string)count($rows)).' de '.esc_html((string)count($d['variants'])).' variantes revisadas. Los indicadores superiores corresponden al experimento completo.</p>';
        self::table($rows,true);
        echo '<details class="bk-card bk-collapsible" id="bk-marketing-nonpaid"><summary>Pedidos no atribuidos a publicidad</summary><p>No entran en CPA ni ROAS de publicidad.</p><div class="bk-scroll"><table class="widefat striped"><thead><tr><th scope="col">Clasificación</th><th scope="col">Pedidos</th><th scope="col">Retenidos</th><th scope="col">Ingresos retenidos</th></tr></thead><tbody>';
        $classes=['ambiguous'=>'Ambiguos','organic'=>'Orgánicos','unattributed'=>'No atribuidos'];
        foreach($d['nonpaid'] as $r){
            echo '<tr><th scope="row">'.esc_html($classes[$r['classification']]).'</th>';
            self::cell((string)$r['placed_orders']);self::cell((string)$r['retained_orders']);self::cell(self::money($r['retained_revenue_minor']));echo '</tr>';
        }
        echo '</tbody></table></div></details><details><summary>Referencias de integridad</summary>';
        foreach(['archive_ref','policy_ref','ledger_head_sha256','manifest_sha256','metrics_sha256','sales_sha256',
                 'attribution_sha256','baseline_sha256','policy_sha256','evaluation_sha256'] as $k)
            echo '<p>'.esc_html($k).': <code>'.esc_html($d[$k]).'</code></p>';
        echo '</details><p>Los hashes no autentican fuentes. Esta vista no es una conexión en vivo ni permite decisiones.</p></div>';
    }
}
