<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;
require_once dirname(__DIR__).'/Pricing/PricingPreview.php';
use Bakata\Core\Pricing\{UnitCosts,PricingPolicy,PricingPreview};

/** Ephemeral prepaid one-unit scenario; no storage or external calls. */
final class VisibleCatalogSimulation {
    public const FIELDS=[
        'price'=>'Precio bruto de venta (COP)','supplier'=>'Costo unitario proveedor (COP)',
        'shipping'=>'Flete asumido por Bakatá (COP)','fixed_fee'=>'Comisiones fijas (COP)',
        'returns'=>'Reserva por devoluciones (COP)','other'=>'Otros costos unitarios (COP)',
        'ads'=>'Publicidad por venta (COP)','fee_pct'=>'Deducciones variables (%)',
        'target_pct'=>'Margen de contribución objetivo (%)',
    ];
    public const MAX_PRICE=1000000000; // centavos, 10 millones COP
    private static function decimal(string $v,int $max): int {
        if (!preg_match('/\A(?:0|[1-9][0-9]{0,7})(?:\.[0-9]{1,2})?\z/D',$v)) throw new \InvalidArgumentException('Decimal');
        $parts=explode('.',$v,2);
        $n=(int)$parts[0]*100+(int)str_pad($parts[1]??'',2,'0');
        if ($n>$max) throw new \InvalidArgumentException('Bound');
        return $n;
    }
    public static function calculate(array $input): array {
        if (count($input)!==count(self::FIELDS)||array_diff_key($input,self::FIELDS)) throw new \InvalidArgumentException('Fields');
        $v=[];$missing=[];
        foreach (self::FIELDS as $k=>$label) {
            if (!is_string($input[$k]??null)||strlen($input[$k])>16) throw new \InvalidArgumentException('Field');
            if ($input[$k]==='') {$missing[]=$k;continue;}
            $v[$k]=self::decimal($input[$k],str_ends_with($k,'_pct')?9999:self::MAX_PRICE);
        }
        if ($missing) return ['state'=>'incomplete','missing'=>$missing];
        if ($v['price']===0) throw new \InvalidArgumentException('Price');
        $cost=new UnitCosts('COP',2,$v['supplier'],$v['shipping'],$v['fixed_fee'],$v['returns'],$v['other']+$v['ads']);
        $policy=new PricingPolicy('COP',2,$v['fee_pct'],$v['target_pct'],100000,self::MAX_PRICE);
        $engine=new PricingPreview();$q=$engine->evaluate($cost,$policy,$v['price']);
        $minimum=static function(int $target) use($engine,$cost,$v): ?int {
            try {return $engine->propose($cost,new PricingPolicy('COP',2,$v['fee_pct'],$target,100000,self::MAX_PRICE))->priceMinor;}
            catch (\RuntimeException) {return null;}
        };
        $beforeAds=$q->contributionMinor+$v['ads'];
        $targetAmount=intdiv($v['price']*$v['target_pct']+9999,10000);
        return ['state'=>'scenario','contribution_minor'=>$q->contributionMinor,'margin_bps'=>$q->contributionBps,
            'fixed_minor'=>$q->fixedCostsMinor,'variable_minor'=>$q->variableDeductionsMinor,
            'meets_target'=>$q->meetsTarget,'break_even_minor'=>$minimum(0),'target_price_minor'=>$minimum($v['target_pct']),
            'ad_break_even_minor'=>$beforeAds>=0?$beforeAds:null,
            'ad_target_minor'=>$beforeAds>=$targetAmount?$beforeAds-$targetAmount:null,'commercial_authorized'=>false];
    }
    public static function url(string $id): string {
        return add_query_arg(['page'=>VisibleCatalogPanel::SLUG,'bk_simulation'=>$id],admin_url('admin.php'));
    }
    private static function money(?int $minor): string {
        return $minor===null?'No viable':'$'.number_format($minor/100,2,',','.');
    }
    public static function render(string $id): void {
        if (!current_user_can(AdminPanel::CAPABILITY)) wp_die('Acceso no autorizado.','',['response'=>403]);
        if (!preg_match('/\A[a-f0-9]{64}\z/D',$id)) throw new \InvalidArgumentException('Identity');
        $row=VisibleCatalogPanel::observedLatest($id);
        if (!$row) throw new \RuntimeException('Observation missing');
        $v=json_decode($row['payload'],true,12,JSON_THROW_ON_ERROR);
        $input=array_fill_keys(array_keys(self::FIELDS),'');$input['target_pct']='20';
        $result=null;$error='';
        if (($_SERVER['REQUEST_METHOD']??'')==='POST') {
            if (!is_string($_POST['bk_sim_nonce']??null)||!wp_verify_nonce(wp_unslash($_POST['bk_sim_nonce']),'bk_sim_'.$id)) wp_die('Acceso no autorizado.','',['response'=>403]);
            if (($_POST['bk_sim_at']??null)!==$row['observed_at']||($_POST['bk_sim_digest']??null)!==$row['digest']) {
                $error='La observación cambió. Revisa los datos actuales y vuelve a introducir los supuestos.';
            } else {
                try {
                    foreach (self::FIELDS as $k=>$label) {
                        $raw=$_POST['bk_sim_'.$k]??null;
                        if (!is_string($raw)||strlen($raw)>16) throw new \InvalidArgumentException('Field');
                        $input[$k]=wp_unslash($raw);
                    }
                    $result=self::calculate($input);
                } catch (\InvalidArgumentException) {$error='Usa números no negativos, punto decimal opcional (2 cifras), precio positivo y porcentajes compatibles.';}
            }
        }
        echo '<section class="bk-card"><h2>Simular rentabilidad: '.esc_html($v['title']).'</h2>';
        echo '<p>ID '.esc_html($v['external_id']).' · Observación UTC '.esc_html($row['observed_at']).'</p>';
        echo '<p>Precio mostrado: '.esc_html((string)($v['display_price']??'Sin dato')).' · Sugerido: '.esc_html((string)($v['suggested_price']??'Sin dato')).'. Referencias del catálogo, no costo confirmado ni precio de mercado. Verifica moneda, variante y vigencia.</p>';
        echo '<p>Escenario hipotético de una unidad con pago anticipado, COP. No guarda costos ni cambia WooCommerce. Introduce cero solo si corresponde e incluye impuestos y deducciones aplicables. No modela COD ni fallos de entrega.</p>';
        if ($error!=='') echo '<p role="alert">'.esc_html($error).'</p>';
        echo '<form method="post" action="'.esc_url(self::url($id)).'">';
        wp_nonce_field('bk_sim_'.$id,'bk_sim_nonce',false);
        foreach (['at'=>$row['observed_at'],'digest'=>$row['digest']] as $k=>$value) echo '<input type="hidden" name="bk_sim_'.esc_attr($k).'" value="'.esc_attr($value).'">';
        foreach (self::FIELDS as $k=>$label) echo '<p><label for="bk_sim_'.esc_attr($k).'">'.esc_html($label).'</label><br><input id="bk_sim_'.esc_attr($k).'" name="bk_sim_'.esc_attr($k).'" inputmode="decimal" maxlength="16" value="'.esc_attr($input[$k]).'"></p>';
        submit_button('Calcular escenario','primary','bk_sim_submit',false);echo '</form>';
        if ($result!==null&&$result['state']==='incomplete') echo '<p role="status">Faltan: '.esc_html(implode('; ',array_map(static fn($k)=>self::FIELDS[$k],$result['missing']))).'. No se calcula con datos desconocidos.</p>';
        if ($result!==null&&$result['state']==='scenario') {
            $labels=['fixed_minor'=>'Costos fijos imputados (incluye publicidad)','variable_minor'=>'Deducciones variables','contribution_minor'=>'Contribución después de publicidad','break_even_minor'=>'Precio de equilibrio (pasos de $1.000)','target_price_minor'=>'Precio mínimo para margen objetivo (pasos de $1.000)','ad_break_even_minor'=>'CPA máximo de equilibrio','ad_target_minor'=>'CPA máximo para margen objetivo'];
            echo '<h3>Resultado hipotético por unidad</h3><table class="widefat striped"><tbody>';
            foreach ($labels as $k=>$label) echo '<tr><th>'.esc_html($label).'</th><td>'.esc_html(self::money($result[$k])).'</td></tr>';
            echo '<tr><th>Margen de contribución</th><td>'.esc_html(number_format($result['margin_bps']/100,2,',','.')).'%</td></tr></tbody></table>';
            echo '<p>'.esc_html($result['meets_target']?'Alcanza el margen objetivo bajo estos supuestos.':'No alcanza el margen objetivo bajo estos supuestos.').' Techo simulado $10.000.000. No equivale a beneficio neto ni autoriza gasto.</p>';
        }
        echo '<p><a class="button" href="'.esc_url(add_query_arg(['page'=>VisibleCatalogPanel::SLUG,'bk_quality'=>'1'],admin_url('admin.php'))).'">Volver a preselección</a> <a class="button" href="'.esc_url(ObservedMarketEvidence::url($id)).'">Abrir expediente</a></p></section>';
    }
}
