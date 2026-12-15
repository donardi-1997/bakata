<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Manual evidence preparation for the offline Python evaluator. No persistence or dispatch. */
final class VisibleTrendRadar
{
    public const MARKETS=['US'=>'Estados Unidos','ES'=>'España','MX'=>'México','BR'=>'Brasil','GB'=>'Reino Unido','DE'=>'Alemania','CL'=>'Chile','CO'=>'Colombia'];
    private const FIELDS=['status','date','queries','evidence','ads'];
    private const SELLER_FIELDS=['status','date','sources','evidence','sellers'];

    private static function text(array $v,string $k,int $max=128): string
    {
        if (!is_string($v[$k]??null)||strlen($v[$k])>$max) throw new \InvalidArgumentException('Field');
        return trim($v[$k]);
    }
    private static function reference(string $v): string
    {
        if (!preg_match('/\A[A-Za-z0-9._-]{1,128}\z/D',$v)) throw new \InvalidArgumentException('Reference');
        return $v;
    }
    private static function date(string $v,string $latest): string
    {
        $d=\DateTimeImmutable::createFromFormat('!Y-m-d',$v,new \DateTimeZone('UTC'));
        if (!$d||$d->format('Y-m-d')!==$v||$v<'2000-01-01'||$v>'2099-12-31'||$v>$latest) throw new \InvalidArgumentException('Date');
        return $v;
    }
    private static function refs(string $v,int $cap): array
    {
        if ($v==='') return [];
        $out=array_map(static fn($s)=>self::reference(trim($s)),explode(',',$v));
        if (count($out)>$cap||count(array_unique($out))!==count($out)) throw new \InvalidArgumentException('References');
        return $out;
    }
    private static function status(string $s): string
    {
        if (!in_array($s,['omit','reviewed','partial','unavailable'],true)) throw new \InvalidArgumentException('Status');
        return $s;
    }
    private static function shape(array $v,array $keys): void
    {
        if (count($v)!==count($keys)||array_diff_key($v,array_fill_keys($keys,true))) throw new \InvalidArgumentException('Fields');
    }
    public static function blank(): array
    {
        return ['markets'=>array_fill_keys(array_keys(self::MARKETS),['status'=>'omit','date'=>'','queries'=>'','evidence'=>'','ads'=>'']),
            'local_sellers'=>['status'=>'omit','date'=>'','sources'=>'','evidence'=>'','sellers'=>'']];
    }
    public static function packet(array $row,array $input,string $today): array
    {
        self::date($today,'2099-12-31');
        foreach (['identity','digest'] as $k) self::reference(self::text($row,$k,64));
        if (!preg_match('/\A[a-f0-9]{64}\z/D',$row['identity'])||!preg_match('/\A[a-f0-9]{64}\z/D',$row['digest'])
            ||!is_string($row['observed_at']??null)||!preg_match('/\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z\z/D',$row['observed_at'])) throw new \InvalidArgumentException('Observation');
        self::shape($input,['markets','local_sellers']);
        if (!is_array($input['markets'])||!is_array($input['local_sellers'])) throw new \InvalidArgumentException('Input');
        self::shape($input['markets'],array_keys(self::MARKETS));
        $markets=[];$global=[];
        foreach (self::MARKETS as $country=>$label) {
            $m=$input['markets'][$country];
            if (!is_array($m)) throw new \InvalidArgumentException('Market');
            self::shape($m,self::FIELDS);
            $status=self::status(self::text($m,'status'));
            $date=self::text($m,'date');$queries=self::text($m,'queries',1290);$evidence=self::text($m,'evidence');$ads=self::text($m,'ads',45000);
            if ($status==='omit') {if ($date!==''||$queries!==''||$evidence!==''||$ads!=='') throw new \InvalidArgumentException('Omitted market has data');continue;}
            $date=self::date($date,$today);$queries=self::refs($queries,10);$evidence=self::reference($evidence);
            if ($status==='reviewed'&&!$queries) throw new \InvalidArgumentException('Queries');
            $entries=[];$seen=[];
            foreach ($ads===''?[]:preg_split('/\r\n|\r|\n/',$ads) as $line) {
                $parts=array_map('trim',explode('|',$line));
                if (count($parts)!==6||count($entries)>=100||$status==='unavailable') throw new \InvalidArgumentException('Ads');
                [$id,$group,$start,$active,$matched,$receipt]=$parts;
                foreach ([$id,$group,$receipt] as $value) self::reference($value);
                if (isset($seen[$id])||(isset($global[$id])&&$global[$id]!==$group)||!in_array($active,['0','1'],true)||!in_array($matched,['0','1'],true)) throw new \InvalidArgumentException('Ad binding');
                $seen[$id]=true;$global[$id]=$group;
                $entries[]=['ad_ref'=>$id,'advertiser_group_ref'=>$group,'started_on'=>self::date($start,$date),'active'=>$active==='1','match_reviewed'=>$matched==='1','evidence_ref'=>$receipt];
            }
            $markets[]=['country'=>$country,'observed_on'=>$date,'status'=>$status,'query_refs'=>$queries,'evidence_ref'=>$evidence,'ads'=>$entries];
        }
        $v=$input['local_sellers'];self::shape($v,self::SELLER_FIELDS);
        $status=self::status(self::text($v,'status'));$date=self::text($v,'date');$sources=self::text($v,'sources',1290);$evidence=self::text($v,'evidence');$sellers=self::text($v,'sellers',12900);
        $local=null;
        if ($status==='omit') {
            if ($date!==''||$sources!==''||$evidence!==''||$sellers!=='') throw new \InvalidArgumentException('Omitted sellers have data');
        } else {
            $local=['observed_on'=>self::date($date,$today),'status'=>$status,'source_refs'=>self::refs($sources,10),'seller_refs'=>self::refs($sellers,100),'evidence_ref'=>self::reference($evidence)];
            if ($status==='unavailable'&&$local['seller_refs']) throw new \InvalidArgumentException('Unavailable seller sample');
        }
        return ['schema'=>'bakata-trend-radar-packet-v1','observation'=>['identity'=>$row['identity'],'observed_at'=>$row['observed_at'],'digest'=>$row['digest']],
            'evidence'=>['product_ref'=>$row['identity'],'as_of'=>$today,'markets'=>$markets,'local_sellers'=>$local],
            'commercial_authorized'=>false,'dispatch_authorized'=>false];
    }
    private static function statusSelect(string $name,string $value,string $ariaLabel): void
    {
        echo '<select name="'.esc_attr($name).'" aria-label="'.esc_attr($ariaLabel).'">';
        foreach (['omit'=>'Sin investigar','reviewed'=>'Muestra revisada','partial'=>'Parcial','unavailable'=>'No disponible'] as $k=>$label)
            echo '<option value="'.esc_attr($k).'"'.selected($value,$k,false).'>'.esc_html($label).'</option>';
        echo '</select>';
    }
    private static function field(string $name,string $label,string $value,int $max,string $type='text'): void
    {
        echo '<label>'.esc_html($label).' <input type="'.esc_attr($type).'" name="'.esc_attr($name).'" maxlength="'.esc_attr((string)$max).'" value="'.esc_attr($value).'"></label> ';
    }
    public static function render(array $row): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) return;
        $id=$row['identity'];$input=self::blank();$packet=null;$error='';
        if (($_SERVER['REQUEST_METHOD']??'')==='POST'&&isset($_POST['bk_trend_prepare'])) {
            if (!is_string($_POST['bk_trend_nonce']??null)||!wp_verify_nonce(wp_unslash($_POST['bk_trend_nonce']),'bk_trend_'.$id)) wp_die('Acceso no autorizado.','',['response'=>403]);
            if (($_POST['bk_trend_at']??null)!==$row['observed_at']||($_POST['bk_trend_digest']??null)!==$row['digest']) $error='La observación cambió. Revisa el expediente actual.';
            else {
                try {
                    if (!is_array($_POST['bk_trend']??null)) throw new \InvalidArgumentException('Input');
                    $candidate=wp_unslash($_POST['bk_trend']);
                    $packet=self::packet($row,$candidate,gmdate('Y-m-d'));
                    $input=$candidate;
                } catch (\InvalidArgumentException) {$error='Revisa fechas, estados, referencias ASCII únicas y las seis columnas de cada anuncio. No se generó un paquete.';}
            }
        }
        echo '<section class="bk-card" id="bk-trend-radar"><h2>Trend Radar · Evidencia internacional</h2>';
        echo '<p>Registra muestras revisadas manualmente de un producto equivalente. <a href="https://www.facebook.com/ads/library/" target="_blank" rel="noopener noreferrer">Abrir Meta Ads Library</a>. No se consulta Meta desde el servidor.</p>';
        echo '<p>Usa referencias locales a evidencias conservadas por el operador (IDs de anuncio, capturas, términos, grupos de empresas y vendedores). Sin espacios: letras, números, punto, guion o guion bajo. Reutiliza la misma referencia de grupo para la misma empresa en distintos países.</p>';
        echo '<p>Formato de cada anuncio, una línea: <code>ID | grupo | AAAA-MM-DD | activo 1/0 | equivalencia revisada 1/0 | evidencia</code>. La fecha es el inicio mostrado, no ventas ni entrega continua. Un campo vacío sin muestra revisada no se interpreta como cero.</p>';
        if ($error!=='') echo '<p role="alert">'.esc_html($error).'</p>';
        echo '<form method="post" action="'.esc_url(ObservedMarketEvidence::url($id)).'#bk-trend-radar">';
        wp_nonce_field('bk_trend_'.$id,'bk_trend_nonce',false);
        foreach (['at'=>$row['observed_at'],'digest'=>$row['digest']] as $k=>$value) echo '<input type="hidden" name="bk_trend_'.esc_attr($k).'" value="'.esc_attr($value).'">';
        foreach (self::MARKETS as $country=>$label) {
            $m=$input['markets'][$country];$prefix='bk_trend[markets]['.$country.']';
            echo '<details'.($m['status']!=='omit'?' open':'').'><summary>'.esc_html($label).'</summary><p>';
            self::statusSelect($prefix.'[status]',$m['status'],$label);
            self::field($prefix.'[date]','Fecha UTC',$m['date'],10,'date');
            self::field($prefix.'[queries]','Referencias de consultas (coma)',$m['queries'],1290);
            self::field($prefix.'[evidence]','Referencia de muestra',$m['evidence'],128);
            echo '</p><label>Anuncios<br><textarea class="large-text" name="'.esc_attr($prefix.'[ads]').'" rows="4" maxlength="45000">'.esc_textarea($m['ads']).'</textarea></label></details>';
        }
        $m=$input['local_sellers'];$prefix='bk_trend[local_sellers]';
        echo '<h3>Competencia comercial en Colombia</h3><p>';
        self::statusSelect($prefix.'[status]',$m['status'],'Competencia comercial en Colombia');
        self::field($prefix.'[date]','Fecha UTC',$m['date'],10,'date');
        self::field($prefix.'[sources]','Referencias de fuentes (coma)',$m['sources'],1290);
        self::field($prefix.'[evidence]','Referencia de muestra',$m['evidence'],128);
        echo '</p><label>Vendedores distintos equivalentes (referencias separadas por coma)<br><textarea name="'.esc_attr($prefix.'[sellers]').'" class="large-text" maxlength="12900" rows="3">'.esc_textarea($m['sellers']).'</textarea></label>';
        submit_button('Preparar evidencia para evaluación local','primary','bk_trend_prepare',false);
        echo '</form>';
        if ($packet!==null) {
            echo '<h3>Paquete preparado · pendiente de evaluación</h3><p>Copia el JSON a un archivo privado. No se guarda ni se envía automáticamente. Desde el checkout revisado, ejecuta <code>PYTHONPATH=services/intelligence python3 -m intelligence.international_ad_packet &lt; evidencia.json</code>. No pegues credenciales ni datos personales en las referencias.</p>';
            echo '<textarea readonly class="large-text" rows="10">'.esc_textarea(json_encode($packet,JSON_THROW_ON_ERROR|JSON_PRETTY_PRINT|JSON_UNESCAPED_UNICODE)).'</textarea>';
        }
        require_once __DIR__.'/TrendRadarPublishedView.php';
        $now=time();
        $view=TrendRadarPublishedView::join([$row],TrendRadarPublishedView::read($now),$now);
        echo '<h3>Resultado de la última publicación local</h3><p>'.TrendRadarPublishedView::cell($view['rows'][$id]).'</p>';
        echo '<p>Preparar evidencia no confirma demanda, ventas, saturación ni autoriza publicidad. La evaluación y publicación siguen siendo pasos locales del operador.</p></section>';
    }
}
