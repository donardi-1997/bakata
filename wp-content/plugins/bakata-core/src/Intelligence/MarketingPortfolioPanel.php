<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

final class MarketingPortfolioPanel
{
    public const SLUG='bakata-marketing-portfolio';
    public static function register():void {add_action('admin_menu',[self::class,'menu'],29);}
    public static function menu():void {
        add_submenu_page(AdminPanel::SLUG,'Portafolio de marketing','Portafolio de marketing',
            AdminPanel::CAPABILITY,self::SLUG,[self::class,'render']);
    }
    private static function money(int $v):string {return CommercialCenterSnapshot::money((string)$v);}
    private static function ratio(?array $r,bool $money=false):string {
        if($r===null)return 'Sin datos';
        $v=$r['numerator']/$r['denominator'];
        return $money?'COP '.number_format($v/100,2,',','.'):number_format($v,2,',','.').'x';
    }
    private static function cell(string $v):void {echo '<td>'.esc_html($v).'</td>';}
    public static function render():void {
        if(!current_user_can(AdminPanel::CAPABILITY))wp_die('Acceso no autorizado.','',['response'=>403]);
        echo '<div class="wrap bk-intel">'.AdminCharts::header('Portafolio de marketing','Solo lectura. Evaluaciones históricas seleccionadas; no autorizan gasto ni ejecución.');
        if(!MarketingPortfolioView::enabled()){
            echo AdminCharts::emptyState('Publicación del portafolio no habilitada','La publicación del portafolio de marketing no está habilitada en esta instalación. No se muestran experimentos simulados.');
            echo '<p>Para consultar candidatos reales, abre el <a href="'.esc_url(admin_url('admin.php?page=bakata-funnel')).'">embudo de inteligencia</a>.</p></div>';return;
        }
        $p=MarketingPortfolioView::read();
        $labels=['fresh'=>'Publicación disponible','missing'=>'Sin publicación','stale'=>'Publicación vencida','invalid'=>'Publicación inválida'];
        echo '<p role="status">'.esc_html($labels[$p['status']]).'</p>';
        if($p['data']===null){echo AdminCharts::emptyState('Sin publicación del portafolio','No hay datos del portafolio de marketing publicados para mostrar.').'</div>';return;}
        self::table($p['data']);
        echo '</div>';
    }
    public static function filterExperiments(array $rows,string $platform,string $action,string $query=''):array {
        return array_values(array_filter($rows,static fn($r)=>($platform===''||$r['platform']===$platform)&&($action===''||$r['recommendation']===$action)&&($query===''||stripos($r['product_ref'].' '.$r['experiment_ref'],$query)!==false)));
    }
    private static function param(string $key):string {
        return isset($_GET[$key])&&is_string($_GET[$key])?sanitize_text_field(wp_unslash($_GET[$key])):'';
    }
    private static function table(array $d):void {
        echo '<p>Experimentos revisados seleccionados: '.esc_html((string)$d['experiment_count']).' de '
            .esc_html((string)$d['ledger_experiment_count']).' registrados. Fecha UTC: '.esc_html($d['as_of'])
            .' · Revisión del ledger: '.esc_html((string)$d['ledger_revision']).'</p>';
        echo '<p>No se calculan totales globales: cobertura de costes entre experimentos no verificada. ROAS y CPA corresponden solo a pedidos atribuidos a publicidad.</p>';
        $actions=[];foreach(MarketingCenterSnapshot::ACTIONS as $key=>$label) if($key!=='candidate-review') {
            $actions[]=['label'=>$label,'value'=>count(self::filterExperiments($d['experiments'],'',$key)),'tone'=>MarketingCenterPanel::reviewTone($key)];
        }
        echo AdminCharts::kpis([
            ['label'=>'Experimentos seleccionados','value'=>(string)$d['experiment_count'],'hint'=>'Cobertura de la publicación'],
            ['label'=>'Registrados en ledger','value'=>(string)$d['ledger_experiment_count'],'hint'=>'No implica evaluación completa','tone'=>'muted'],
        ]);
        echo '<section class="bk-card">'.AdminCharts::bars('Recomendaciones de experimentos seleccionados',$actions).'</section>';
        $platform=self::param('bk_platform');$action=self::param('bk_action');$query=substr(self::param('bk_q'),0,128);
        $platforms=['meta'=>'Meta','google'=>'Google','tiktok'=>'TikTok'];
        if(!isset($platforms[$platform])) $platform='';
        if(!isset(MarketingCenterSnapshot::ACTIONS[$action])||$action==='candidate-review') $action='';
        $rows=self::filterExperiments($d['experiments'],$platform,$action,$query);
        echo '<form class="bk-card bk-marketing-filters" method="get" action="'.esc_url(admin_url('admin.php')).'"><input type="hidden" name="page" value="'.esc_attr(self::SLUG).'"><div class="bk-filters"><label for="bk-portfolio-query">Producto o experimento<input id="bk-portfolio-query" name="bk_q" maxlength="128" value="'.esc_attr($query).'"></label><label for="bk-portfolio-platform">Canal<select id="bk-portfolio-platform" name="bk_platform"><option value="">Todos</option>';
        foreach($platforms as $key=>$label) echo '<option value="'.esc_attr($key).'"'.selected($platform,$key,false).'>'.esc_html($label).'</option>';
        echo '</select></label><label for="bk-portfolio-action">Recomendación<select id="bk-portfolio-action" name="bk_action"><option value="">Todas</option>';
        foreach(MarketingCenterSnapshot::ACTIONS as $key=>$label) if($key!=='candidate-review') echo '<option value="'.esc_attr($key).'"'.selected($action,$key,false).'>'.esc_html($label).'</option>';
        echo '</select></label><div class="bk-product__actions">';submit_button('Filtrar experimentos','secondary','bk_portfolio_filter',false);
        echo ' <a class="button" href="'.esc_url(admin_url('admin.php?page='.self::SLUG)).'">Limpiar filtros</a></div></div></form><p class="bk-muted">Mostrando '.esc_html((string)count($rows)).' de '.esc_html((string)$d['experiment_count']).' experimentos seleccionados.</p>';
        echo '<div class="bk-scroll"><table class="widefat striped"><caption class="screen-reader-text">Experimentos seleccionados</caption><thead><tr>';
        foreach(['Producto / experimento','Canal','Ventana UTC','Campañas / variantes','Gasto','Pedidos / retenidos','CPA retenido','ROAS retenido','Contribución','Revisión'] as $h)
            echo '<th scope="col">'.esc_html($h).'</th>';
        echo '</tr></thead><tbody>';
        foreach($rows as $r){
            $t=$r['totals'];$a=$r['paid_attributed'];
            echo '<tr><th scope="row">'.esc_html($r['product_ref'].' / '.$r['experiment_ref']).'<p><a href="'.esc_url(add_query_arg(['page'=>MarketingCenterPanel::SLUG,'bk_product'=>$r['product_ref'],'bk_experiment'=>$r['experiment_ref'],'bk_evaluation'=>$r['evaluation_sha256']],admin_url('admin.php'))).'">Consultar evaluación publicada</a></p><p class="bk-muted">Solo si coincide la publicación vigente.</p></th>';
            self::cell($r['platform']);self::cell($r['start_utc'].' — '.$r['end_utc']);
            self::cell($r['campaign_count'].' / '.$r['variant_count']);self::cell(self::money($t['ad_spend_minor']));
            self::cell($t['placed_orders'].' / '.$t['retained_orders']);self::cell(self::ratio($a['cpa_retained_minor'],true));
            self::cell(self::ratio($a['roas_retained']));self::cell(self::money($t['contribution_minor']));
            echo '<td>'.AdminCharts::badge(MarketingCenterSnapshot::ACTIONS[$r['recommendation']],MarketingCenterPanel::reviewTone($r['recommendation'])).'<details><summary>Motivos y evidencias</summary><ul>';
            foreach($r['reasons'] as $reason)echo '<li>'.esc_html($reason).'</li>';
            echo '</ul><p>Revisión #'.esc_html((string)$r['review_revision']).'</p>';
            foreach(['review_head_sha256','config_sha256','metrics_sha256','sales_sha256','evaluation_sha256'] as $k)
                echo '<p>'.esc_html($k).': <code>'.esc_html($r[$k]).'</code></p>';
            echo '</details></td></tr>';
        }
        if(!$rows) echo '<tr><td colspan="10">No hay experimentos para estos filtros.</td></tr>';
        echo '</tbody></table></div><details class="bk-card bk-collapsible"><summary>Integridad del portafolio</summary><p>Hash del portafolio: <code>'.esc_html($d['portfolio_sha256']).'</code>. No autentica fuentes ni prueba causalidad.</p></details>';
    }
}
