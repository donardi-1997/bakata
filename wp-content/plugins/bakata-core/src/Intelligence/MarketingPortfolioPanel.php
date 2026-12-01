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
        echo '<div class="wrap bk-intel">'.AdminCharts::header('Portafolio de marketing Bakatá','Solo lectura. Evaluaciones históricas seleccionadas; no autorizan gasto ni ejecución.');
        if(!MarketingPortfolioView::enabled()){
            echo '<p>Publicación del portafolio no habilitada.</p></div>';return;
        }
        $p=MarketingPortfolioView::read();
        $labels=['fresh'=>'Publicación disponible','missing'=>'Sin publicación','stale'=>'Publicación vencida','invalid'=>'Publicación inválida'];
        echo '<p role="status">'.esc_html($labels[$p['status']]).'</p>';
        if($p['data']===null){echo '</div>';return;}
        self::table($p['data']);
        echo '</div>';
    }
    private static function table(array $d):void {
        echo '<p>Experimentos revisados seleccionados: '.esc_html((string)$d['experiment_count']).' de '
            .esc_html((string)$d['ledger_experiment_count']).' registrados. Fecha UTC: '.esc_html($d['as_of'])
            .' · Revisión del ledger: '.esc_html((string)$d['ledger_revision']).'</p>';
        echo '<p>No se calculan totales globales: cobertura de costes entre experimentos no verificada. ROAS y CPA corresponden solo a pedidos atribuidos a publicidad.</p>';
        echo '<div style="overflow-x:auto"><table class="widefat striped"><caption class="screen-reader-text">Experimentos seleccionados</caption><thead><tr>';
        foreach(['Producto / experimento','Canal','Ventana UTC','Campañas / variantes','Gasto','Pedidos / retenidos','CPA retenido','ROAS retenido','Contribución','Revisión'] as $h)
            echo '<th scope="col">'.esc_html($h).'</th>';
        echo '</tr></thead><tbody>';
        foreach($d['experiments'] as $r){
            $t=$r['totals'];$a=$r['paid_attributed'];
            echo '<tr><th scope="row">'.esc_html($r['product_ref'].' / '.$r['experiment_ref']).'</th>';
            self::cell($r['platform']);self::cell($r['start_utc'].' — '.$r['end_utc']);
            self::cell($r['campaign_count'].' / '.$r['variant_count']);self::cell(self::money($t['ad_spend_minor']));
            self::cell($t['placed_orders'].' / '.$t['retained_orders']);self::cell(self::ratio($a['cpa_retained_minor'],true));
            self::cell(self::ratio($a['roas_retained']));self::cell(self::money($t['contribution_minor']));
            echo '<td>'.esc_html(MarketingCenterSnapshot::ACTIONS[$r['recommendation']]).'<details><summary>Motivos y evidencias</summary><ul>';
            foreach($r['reasons'] as $reason)echo '<li>'.esc_html($reason).'</li>';
            echo '</ul><p>Revisión #'.esc_html((string)$r['review_revision']).'</p>';
            foreach(['review_head_sha256','config_sha256','metrics_sha256','sales_sha256','evaluation_sha256'] as $k)
                echo '<p>'.esc_html($k).': <code>'.esc_html($r[$k]).'</code></p>';
            echo '</details></td></tr>';
        }
        echo '</tbody></table></div><p>Hash del portafolio: <code>'.esc_html($d['portfolio_sha256']).'</code>. No autentica fuentes ni prueba causalidad.</p>';
    }
}
