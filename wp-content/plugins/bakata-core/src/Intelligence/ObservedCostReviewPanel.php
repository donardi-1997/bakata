<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Private admin entry points for the local review ledger, not an economics engine. */
final class ObservedCostReviewPanel
{
    private const SAVE='bakata_observed_cost_record';
    private const REVOKE='bakata_observed_cost_revoke';
    private const LABELS=[
        'sale_price_minor'=>'Precio de venta propuesto','supplier_cost_minor'=>'Costo de adquisición',
        'shipping_minor'=>'Costo de envío','fixed_fee_minor'=>'Comisiones fijas',
        'return_reserve_minor'=>'Reserva de devoluciones','other_cost_minor'=>'Otros costos',
        'variable_deduction_bps'=>'Deducciones variables (%)',
    ];
    public static function register(): void
    {
        add_action('admin_post_'.self::SAVE,[self::class,'save']);
        add_action('admin_post_'.self::REVOKE,[self::class,'revoke']);
    }
    /** Parse an explicit COP peso amount or percentage into integer hundredths. */
    public static function minor(string $raw,bool $percent=false): ?int
    {
        if ($raw==='') return null;
        if (!preg_match('/\A(0|[1-9][0-9]{0,10})(?:\.([0-9]{1,2}))?\z/D',$raw,$m))
            throw new \InvalidArgumentException('Amount format');
        $n=(int)$m[1]*100+(int)str_pad($m[2]??'',2,'0');
        if ($n>($percent?10000:1000000000000)) throw new \InvalidArgumentException('Amount limit');
        return $n;
    }
    private static function display(?int $n): string
    {
        return $n===null?'':intdiv($n,100).'.'.str_pad((string)($n%100),2,'0',STR_PAD_LEFT);
    }
    private static function post(string $key,int $max=128): string
    {
        if (!isset($_POST[$key])||!is_string($_POST[$key])||strlen($_POST[$key])>$max)
            throw new \InvalidArgumentException('Input');
        return wp_unslash($_POST[$key]);
    }
    private static function guard(): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) wp_die('Acceso no autorizado.','',['response'=>403]);
        if (($_SERVER['REQUEST_METHOD']??'')!=='POST') wp_die('Método no permitido.','',['response'=>405]);
    }
    private static function id(): string
    {
        $id=$_POST['identity']??null;
        if (!is_string($id)||!preg_match('/\A[a-f0-9]{64}\z/D',$id)) wp_die('Candidato inválido.','',['response'=>400]);
        return $id;
    }
    private static function redirect(string $id,string $result): void
    {
        wp_safe_redirect(add_query_arg('bk_cost_result',$result,ObservedMarketEvidence::url($id)).'#bk-cost-review',303);
        exit;
    }
    public static function save(): void
    {
        self::guard();$id=self::id();
        check_admin_referer(self::SAVE.':'.$id);
        try {
            $inputs=[];
            foreach (self::LABELS as $key=>$label) {
                $value=self::minor(self::post($key,16),$key==='variable_deduction_bps');
                $ref=self::post($key.'_ref');
                $inputs[$key]=['value'=>$value,'evidence_ref'=>$ref===''?null:$ref];
            }
            $until=self::post('valid_until',10);
            if (!preg_match('/\A[1-9][0-9]{0,9}\z/D',$until)) throw new \InvalidArgumentException('Expiry');
            $result=ObservedCostReview::record($id,self::post('observed_at'),self::post('digest'),self::post('expected_revision'),
                ['variant_ref'=>self::post('variant_ref'),'variant_evidence_ref'=>self::post('variant_evidence_ref'),'inputs'=>$inputs],time(),(int)$until)['status'];
        } catch (\InvalidArgumentException|\JsonException) { $result='invalid'; }
        catch (\Throwable) { $result='unavailable'; }
        self::redirect($id,$result);
    }
    public static function revoke(): void
    {
        self::guard();$id=self::id();
        $revision=$_POST['revision_id']??null;
        if (!is_string($revision)||!preg_match('/\A[a-f0-9]{64}\z/D',$revision)) wp_die('Revisión inválida.','',['response'=>400]);
        check_admin_referer(self::REVOKE.':'.$id.':'.$revision);
        try { $result=ObservedCostReview::revoke($id,$revision,self::post('reason'),time()); }
        catch (\InvalidArgumentException|\JsonException) { $result='invalid'; }
        catch (\Throwable) { $result='unavailable'; }
        self::redirect($id,$result);
    }
    private static function hidden(array $fields): void
    {
        foreach ($fields as $key=>$value) echo '<input type="hidden" name="'.esc_attr($key).'" value="'.esc_attr((string)$value).'">';
    }
    private static function reference(string $key,string $label,string $value='',bool $required=false,string $idSuffix=''): void
    {
        $inputId='bk-cost-'.$key.$idSuffix;
        echo '<label for="'.esc_attr($inputId).'">'.esc_html($label).' <input id="'.esc_attr($inputId).'" type="text" name="'.esc_attr($key).'" maxlength="128" pattern="[A-Za-z0-9._\-]+" value="'.esc_attr($value).'"'.($required?' required':'').'></label>';
    }
    public static function render(array $row,array $candidate,int $now): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) return;
        $id=$row['identity'];
        echo '<section class="bk-card" id="bk-cost-review"><h2>Revisión económica · Costos declarados</h2><p>Registro privado de supuestos y referencias. No verifica la fuente, calcula margen ni autoriza una venta.</p>';
        try {
            $current=ObservedCostReview::current($id,$now,['observed_at'=>$row['observed_at'],'digest'=>$row['digest']]);
            $history=ObservedCostReview::history($id);
            $labels=['missing'=>'Sin revisión registrada','recorded'=>'Revisión registrada · no verificada','expired'=>'Revisión vencida','revoked'=>'Revisión revocada','held'=>'Observación retenida','invalid'=>'Revisión inválida'];
            $messages=['saved'=>'Revisión guardada.','replay'=>'Operación ya registrada.','revoked'=>'Revisión revocada.','invalid'=>'Datos inválidos o revisión/observación modificada. Recarga y verifica.','unavailable'=>'No se confirmó la operación.'];
            $notice=$_GET['bk_cost_result']??'';
            if (is_string($notice)&&isset($messages[$notice])) echo '<p role="status">'.esc_html($messages[$notice]).'</p>';
            echo '<p><strong>'.esc_html($labels[$current['status']]??'Estado no disponible').'</strong></p>';
            $review=$current['review'];
            if ($review!==null) {
                echo '<p>Vigencia UTC: '.esc_html(gmdate('Y-m-d H:i:s',$review['valid_until'])).'</p><details class="bk-dossier-disclosure"><summary>Trazabilidad de la revisión económica</summary><p>Revisión <code>'.esc_html($review['review_ref']).'</code></p></details><dl class="bk-detail-facts">';
                foreach (self::LABELS as $key=>$label) {
                    $item=$review['inputs'][$key];$n=$item['value'];
                    echo '<div><dt>'.esc_html($label).'</dt><dd>'.esc_html($n===null?'Sin dato':self::display($n).($key==='variable_deduction_bps'?' %':' COP')).'</dd><dd>'.esc_html($item['evidence_ref']??'Sin evidencia').'</dd></div>';
                }
                echo '</dl>';
            }
            echo '<section id="bk-cost-calculation"><h3>Evaluación económica unitaria</h3>';
            if ($review!==null) {
                try {
                    $result=ObservedCostReview::currentResult($id,['observed_at'=>$row['observed_at'],'digest'=>$row['digest']],$review['review_ref'],$now);
                    if ($result===null) echo '<p>Sin cálculo vigente vinculado.</p>';
                    else {
                        echo '<p>Simulación sobre costos declarados · cálculo UTC '.esc_html(gmdate('Y-m-d H:i:s',$result['calculated_at'])).'. No es rentabilidad verificada ni autorización comercial.</p>';
                        if ($result['status']==='incomplete') {
                            echo '<p>Insumos pendientes: '.esc_html(implode(', ',array_map(static fn($key)=>self::LABELS[$key],$result['missing_inputs']))).'.</p>';
                        } else {
                            $money=static fn(?int $n):string=>$n===null?'No disponible':number_format($n/100,2,',','.').' COP';
                            echo '<dl class="bk-detail-facts">';
                            foreach (['Contribución antes de publicidad'=>$money($result['contribution_minor']),
                                'Margen de contribución'=>number_format((float)$result['margin_pct'],2,',','.').' %',
                                'Techo de publicidad por unidad'=>$money($result['unit_break_even_ad_cost_minor'])] as $label=>$value)
                                echo '<div><dt>'.esc_html($label).'</dt><dd>'.esc_html($value).'</dd></div>';
                            echo '</dl>';
                            if ($result['status']==='nonpositive-contribution') echo '<p>Contribución no positiva. No existe un techo publicitario positivo.</p>';
                        }
                        echo '<p class="bk-muted">Esta evaluación unitaria no incorpora las pérdidas por pedido contraentrega ni demuestra el cumplimiento de un presupuesto.</p>';
                    }
                } catch (\Throwable) { echo '<p role="status">Cálculo no disponible. No se muestran métricas.</p>'; }
            } else echo '<p>Sin cálculo vigente vinculado.</p>';
            echo '</section>';
            echo '<section id="bk-campaign-calculation"><h3>Escenarios contraentrega · Base y estrés</h3>';
            try {
                $campaign=$review===null?null:ObservedCostReview::currentCampaign($id,['observed_at'=>$row['observed_at'],'digest'=>$row['digest']],$review['review_ref'],$now);
                if ($campaign===null) echo '<p>Sin simulación contraentrega vigente vinculada.</p>';
                else {
                    $a=json_decode($campaign['assumptions_payload'],true,12,JSON_THROW_ON_ERROR);
                    $money=static fn(?int $n):string=>$n===null?'No disponible':($n<0?'-':'').self::display(abs($n)).' COP';
                    $plan=$a['plan'];
                    echo '<p>Supuestos declarados · cálculo UTC '.esc_html(gmdate('Y-m-d H:i:s',$campaign['calculated_at'])).' · Vigencia UTC '.esc_html(gmdate('Y-m-d H:i:s',$campaign['campaign_valid_until'])).'. No es un pronóstico ni un límite de gasto activo.</p>';
                    echo '<p>Pedidos modelados: '.esc_html((string)$plan['placed_orders']).' · CPA declarado: '.esc_html($money($plan['ad_cpa_minor'])).' · Límite de pérdida: '.esc_html($money($plan['max_loss_minor'])).'</p>';
                    echo '<p><strong>'.($campaign['campaign_status']==='blocked-by-assumptions'?'Bloqueado por supuestos':'Escenario para revisión · sin autorización').'</strong></p>';
                    $reasonLabels=['nonpositive-expected-test-profit'=>'Resultado esperado no positivo','below-target-profit'=>'Por debajo del objetivo','declared-loss-cap-exceeded'=>'Límite de pérdida excedido'];
                    foreach (['base'=>'Base','stress'=>'Estrés'] as $name=>$title) {
                        $m=$campaign['scenarios'][$name];$mix=$a['scenarios'][$name];
                        echo '<h4>'.esc_html($title).'</h4><p>Retenidos '.esc_html(self::display($mix['retained_bps'])).'% · Fallidos '.esc_html(self::display($mix['failed_delivery_bps'])).'% · Devueltos '.esc_html(self::display($mix['returned_bps'])).'%</p><dl class="bk-detail-facts">';
                        foreach (['Resultado neto esperado de la prueba'=>$money($m['expected_net_test_floor_minor']),
                            'CPA de equilibrio por pedido'=>$money($m['max_break_even_cpa_minor']),
                            'CPA objetivo por pedido'=>$money($m['max_target_cpa_minor']),
                            'CPA máximo según pérdida'=>$money($m['max_loss_cap_cpa_minor']),
                            'Peor pérdida modelada'=>$money($m['worst_case_test_loss_minor']),
                            'Máximo de pedidos según pérdida'=>(string)$m['max_orders_under_loss_cap'],
                            'Gasto publicitario modelado'=>$money($m['planned_ad_spend_minor'])] as $label=>$value)
                            echo '<div><dt>'.esc_html($label).'</dt><dd>'.esc_html($value).'</dd></div>';
                        echo '</dl>';
                        foreach ($m['reasons'] as $reason) echo '<p>'.esc_html($reasonLabels[$reason]).'</p>';
                    }
                    echo '<p class="bk-muted">El máximo de pedidos es una cota condicional, no un volumen recomendado ni una autorización de inversión.</p>';
                }
            } catch (\Throwable) { echo '<p role="status">Simulación contraentrega no disponible. No se muestran métricas.</p>'; }
            echo '</section>';
            $until=min($now+3600,(new \DateTimeImmutable($row['observed_at']))->getTimestamp()+86400);
            if ($candidate['status']==='review' && $until>$now && $current['status']!=='invalid') {
                echo '<details'.($review===null?' open':'').'><summary>Registrar nueva revisión de costos</summary><p>Los importes se ingresan en COP, sin separadores de miles y con punto decimal opcional. Deja importe y referencia vacíos si son desconocidos. Un cero exige referencia. Las referencias son identificadores privados, no enlaces ni secretos. Vigencia de esta propuesta UTC: '.esc_html(gmdate('Y-m-d H:i:s',$until)).'.</p>';
                echo '<form id="bk-cost-record" method="post" action="'.esc_url(admin_url('admin-post.php')).'">';
                self::hidden(['action'=>self::SAVE,'identity'=>$id,'observed_at'=>$row['observed_at'],'digest'=>$row['digest'],
                    'expected_revision'=>$current['revision_id']??'','valid_until'=>$until]);
                wp_nonce_field(self::SAVE.':'.$id);
                echo '<p>';self::reference('variant_ref','Identificador de variante',$review['variant_ref']??'',true);
                echo '</p><p>';self::reference('variant_evidence_ref','Referencia de revisión de variante',$review['variant_evidence_ref']??'',true);echo '</p>';
                foreach (self::LABELS as $key=>$label) {
                    $item=$review['inputs'][$key]??['value'=>null,'evidence_ref'=>null];
                    $inputId='bk-cost-'.$key;
                    echo '<p><label for="'.esc_attr($inputId).'">'.esc_html($label).' <input id="'.esc_attr($inputId).'" type="text" inputmode="decimal" maxlength="14" name="'.esc_attr($key).'" value="'.esc_attr(self::display($item['value'])).'"></label><br>';
                    self::reference($key.'_ref','Referencia de evidencia',$item['evidence_ref']??'');echo '</p>';
                }
                submit_button('Guardar revisión económica','primary','submit',false);
                echo '</form></details>';
            } else echo '<p>Actualiza la observación antes de registrar costos.</p>';
            echo '<h3>Historial de revisiones económicas</h3><p>Las revisiones históricas no se reutilizan automáticamente. Revocar conserva el registro.</p>';
            if (!$history) echo '<p>Sin revisiones todavía.</p>';
            foreach ($history as $h) {
                $same=$h['observed_at']===$row['observed_at']&&$h['observation_digest']===$row['digest'];
                $state=$h['revoked_at']!==null?'Revocada':(!$same?'Observación anterior':
                    ($h['revision_id']!==$current['revision_id']?'Sustituida':($labels[$current['status']]??'Estado no disponible')));
                echo '<details class="bk-cost-history"><summary>'.esc_html(gmdate('Y-m-d H:i:s',(int)$h['reviewed_at']).' UTC · '.$state).'</summary><p>Revisión <code>'.esc_html($h['revision_id']).'</code><br>Observación '.esc_html($h['observed_at']).'<br>Operador '.esc_html($h['review']['reviewer_ref']).'</p><ul>';
                foreach (self::LABELS as $key=>$label) {
                    $item=$h['review']['inputs'][$key];$n=$item['value'];
                    echo '<li>'.esc_html($label.': '.($n===null?'Sin dato':self::display($n).($key==='variable_deduction_bps'?' %':' COP')).' · '.($item['evidence_ref']??'Sin evidencia')).'</li>';
                }
                echo '</ul>';
                if ($h['revoked_at']!==null) {
                    echo '<p>'.esc_html('Revocación UTC: '.gmdate('Y-m-d H:i:s',(int)$h['revoked_at']).' · Operador wp-user-'.$h['revoked_by'].' · Referencia '.$h['revocation_ref']).'</p>';
                } else {
                    echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'">';
                    self::hidden(['action'=>self::REVOKE,'identity'=>$id,'revision_id'=>$h['revision_id']]);
                    wp_nonce_field(self::REVOKE.':'.$id.':'.$h['revision_id']);
                    self::reference('reason','Referencia del motivo de revocación','',true,'-'.$h['revision_id']);
                    submit_button('Revocar revisión','secondary','submit',false);echo '</form>';
                }
                echo '</details>';
            }
        } catch (\Throwable) { echo '<p role="status">Registro económico no disponible. Recarga el expediente.</p>'; }
        finally { echo '</section>'; }
    }
}
