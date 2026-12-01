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
    private static function table(array $rows,bool $variants):void {
        echo '<div style="overflow-x:auto"><table class="widefat striped"><caption class="screen-reader-text">'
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
                echo esc_html(MarketingCenterSnapshot::ACTIONS[$r['recommendation']]);
                echo '<details><summary>Motivos</summary><ul>';
                foreach($r['reasons'] as $reason) echo '<li><code>'.esc_html($reason).'</code></li>';
                echo '</ul></details>';
            }else echo 'Consultar variantes y evaluación de origen';
            echo '</td></tr>';
        }
        echo '</tbody></table></div>';
    }
    public static function render():void {
        if(!current_user_can(AdminPanel::CAPABILITY)) wp_die('Acceso no autorizado.','',['response'=>403]);
        echo '<div class="wrap bk-intel">'.AdminCharts::header('Centro de marketing Bakatá','Solo lectura. Evaluaciones históricas revisadas; no autorizan gasto, publicación ni escalamiento.');
        if(!MarketingPublishedView::enabled()){
            echo '<p>Publicación privada no habilitada.</p></div>';return;
        }
        $p=MarketingPublishedView::read();
        $labels=['fresh'=>'Publicación disponible','missing'=>'Sin publicación','stale'=>'Publicación vencida','invalid'=>'Publicación inválida'];
        echo '<p role="status">'.esc_html($labels[$p['status']]).'</p>';
        $d=$p['data'];
        if($d===null){echo '</div>';return;}
        echo '<p>Producto: <strong>'.esc_html($d['product_ref']).'</strong> · Experimento: '.esc_html($d['experiment_ref'])
            .' · Canal: '.esc_html($d['platform']).' · Revisión #'.esc_html((string)$d['ledger_revision']).'</p>';
        echo '<p>Ventana UTC: '.esc_html($d['start_utc'].' — '.$d['end_utc']).' · Madurez: '.esc_html($d['mature_on'])
            .' · Publicado UTC: '.esc_html(gmdate('Y-m-d H:i:s',$p['published_at'])).'</p>';
        echo '<h2>Resultado del experimento</h2><p><strong>'.esc_html(MarketingCenterSnapshot::ACTIONS[$d['recommendation']]).'</strong></p>';
        $t=$d['totals'];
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
        echo '</ul><h2>Campañas y creatividades pagadas</h2><p>ROAS y CPA excluyen pedidos orgánicos, ambiguos y no atribuidos; la contribución por grupo no incluye costos fijos. Ratios redondeados solo para visualización.</p>';
        $groups=[];
        foreach($d['variants'] as $r){
            $key='c:'.$r['campaign_ref'];
            if(!isset($groups[$key])){
                $groups[$key]=['campaign_ref'=>$r['campaign_ref']];
                foreach(array_merge(MarketingCenterSnapshot::OUTCOMES,['ad_spend_minor','impressions','link_clicks']) as $k) $groups[$key][$k]=0;
            }
            foreach(array_merge(MarketingCenterSnapshot::OUTCOMES,['ad_spend_minor','impressions','link_clicks']) as $k) $groups[$key][$k]+=$r[$k];
        }
        self::table(array_values($groups),false);
        echo '<h3>Variantes</h3>';self::table($d['variants'],true);
        echo '<h2>Pedidos no atribuidos a publicidad</h2><table class="widefat striped"><thead><tr><th scope="col">Clasificación</th><th scope="col">Pedidos</th><th scope="col">Retenidos</th><th scope="col">Ingresos retenidos</th></tr></thead><tbody>';
        $classes=['ambiguous'=>'Ambiguos','organic'=>'Orgánicos','unattributed'=>'No atribuidos'];
        foreach($d['nonpaid'] as $r){
            echo '<tr><th scope="row">'.esc_html($classes[$r['classification']]).'</th>';
            self::cell((string)$r['placed_orders']);self::cell((string)$r['retained_orders']);self::cell(self::money($r['retained_revenue_minor']));echo '</tr>';
        }
        echo '</tbody></table><details><summary>Referencias de integridad</summary>';
        foreach(['archive_ref','policy_ref','ledger_head_sha256','manifest_sha256','metrics_sha256','sales_sha256',
                 'attribution_sha256','baseline_sha256','policy_sha256','evaluation_sha256'] as $k)
            echo '<p>'.esc_html($k).': <code>'.esc_html($d[$k]).'</code></p>';
        echo '</details><p>Los hashes no autentican fuentes. Esta vista no es una conexión en vivo ni permite decisiones.</p></div>';
    }
}
