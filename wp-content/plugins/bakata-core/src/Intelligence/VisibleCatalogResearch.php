<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Advisory research workspace; no dispatch, network, writes or additional authorization. */
final class VisibleCatalogResearch
{
    public const LIMIT=50;
    private const SOURCES=[
        ['label'=>'Mercado Libre Colombia','url'=>'https://www.mercadolibre.com.co/','purpose'=>'Precio, vendedores y señales de ventas únicamente cuando el sitio las muestre. Revisar variante, envío y fecha.','mode'=>'manual'],
        ['label'=>'Google Trends Colombia','url'=>'https://trends.google.com/trends?geo=CO&hl=es-419','purpose'=>'Interés relativo, estacionalidad y consultas relacionadas; no volumen absoluto ni ventas. Comparar 90 días y 12 meses.','mode'=>'manual'],
        ['label'=>'Meta Ad Library','url'=>'https://www.facebook.com/ads/library/','purpose'=>'Anuncios activos, anunciantes y mensajes. Filtrar Colombia y todos los anuncios. No inferir inversión, CPA ni rentabilidad.','mode'=>'manual'],
        ['label'=>'TikTok Creative Center','url'=>'https://ads.tiktok.com/business/creativecenter/inspiration/topads/pc/en?period=30&region=CO','purpose'=>'Formatos, ganchos y ejemplos creativos. No copiar activos ni inferir ventas de una selección de anuncios.','mode'=>'manual'],
    ];

    /** Fixed links only; the product title stays local until the operator searches. */
    public static function guide(): array { return self::SOURCES; }

    /** Requests and attempts are read in bounded chunks using existing ledger contracts. */
    public static function queue(array $shortlist,callable $requestReader,callable $attemptReader): array
    {
        if (!array_is_list($shortlist)||count($shortlist)>self::LIMIT) throw new \InvalidArgumentException('Shortlist scope');
        $seen=[];$output=[];
        $counts=array_fill_keys(['not_requested','pending','reserved','completed','uncertain','unavailable'],0);
        foreach ($shortlist as $row) {
            if (!is_array($row)||!is_string($row['identity']??null)||!preg_match('/\A[a-f0-9]{64}\z/D',$row['identity'])||isset($seen[$row['identity']])
                ||!is_string($row['digest']??null)||!preg_match('/\A[a-f0-9]{64}\z/D',$row['digest'])
                ||!is_string($row['observed_at']??null)||!preg_match('/\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z\z/D',$row['observed_at'])) throw new \InvalidArgumentException('Observation');
            $seen[$row['identity']]=true;
        }
        foreach (array_chunk($shortlist,20) as $chunk) {
            $requests=[];$attempts=[];$available=true;
            try {
                $selection=array_map(static fn($r)=>['identity'=>$r['identity'],'observed_at'=>$r['observed_at'],'payload_sha256'=>$r['digest']],$chunk);
                $requests=$requestReader($selection);
                if (!is_array($requests)||array_diff_key($requests,array_fill_keys(array_column($selection,'identity'),true))) throw new \RuntimeException('Requests');
                $ids=[];
                foreach ($requests as $id=>$r) {
                    if (!is_array($r)||($r['state']??null)!=='pending_integration'||!is_string($r['request_id']??null)||!preg_match('/\A[a-f0-9]{64}\z/D',$r['request_id'])||isset($ids[$r['request_id']])) throw new \RuntimeException('Request');
                    // Revalidate exact request binding; do not associate by title/SKU.
                    $source=null;foreach ($selection as $v) if ($v['identity']===$id) {$source=$v;break;}
                    if ($source===null||!hash_equals(hash('sha256',json_encode(['observed-research-intent-v1',$id,$source['observed_at'],$source['payload_sha256']],JSON_THROW_ON_ERROR)),$r['request_id'])) throw new \RuntimeException('Binding');
                    $ids[$r['request_id']]=true;
                }
                if ($ids) {
                    $attempts=$attemptReader(array_keys($ids));
                    if (!is_array($attempts)||array_diff_key($attempts,$ids)) throw new \RuntimeException('Attempts');
                    foreach ($attempts as $key=>$attempt) if (!is_array($attempt)||($attempt['request_id']??null)!==$key||!in_array($attempt['state']??null,['reserved','completed','uncertain'],true)) throw new \RuntimeException('Attempt');
                }
            } catch (\Throwable) {$available=false;}
            foreach ($chunk as $row) {
                $request=$available?($requests[$row['identity']]??null):null;
                $attempt=$request===null?null:($attempts[$request['request_id']]??null);
                $state=!$available?'unavailable':($request===null?'not_requested':($attempt===null?'pending':$attempt['state']));
                ++$counts[$state];
                $output[$row['identity']]=['state'=>$state,'request'=>$request,'attempt'=>$attempt];
            }
        }
        return ['counts'=>$counts,'rows'=>$output,'commercial_authorized'=>false,'dispatch_authorized'=>false];
    }

    public static function renderGuide(string $title): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) return;
        echo '<section class="bk-card" id="bk-research-sources"><h2>Investigación comercial guiada</h2>';
        echo '<p>Abre las fuentes manualmente y busca el nombre o una descripción genérica equivalente. No hay solicitudes automáticas ni datos enviados al abrir este expediente.</p><p><label>Término inicial (editable para copiar) <input class="large-text" value="'.esc_attr($title).'" maxlength="512"></label></p>';
        echo '<table class="widefat striped"><thead><tr><th>Fuente</th><th>Evidencia a revisar</th></tr></thead><tbody>';
        foreach (self::guide() as $s) echo '<tr><th scope="row"><a href="'.esc_url($s['url'],['https']).'" target="_blank" rel="noopener noreferrer">'.esc_html($s['label']).'</a></th><td>'.esc_html($s['purpose']).'</td></tr>';
        echo '</tbody></table><p>Verifica costo, variante y stock de Dropi en su flujo autorizado antes de vender. Registra las referencias de mercado en el formulario existente, con fecha, URL, precio observado y diferencias de producto. Para señales de demanda/publicidad, anota región, periodo y limitaciones; no inventes precio ni disponibilidad.</p>';
        echo '<p>Los resultados vacíos no prueban ausencia de competencia. Las coincidencias no prueban equivalencia y las señales publicitarias no certifican demanda. Las solicitudes locales no ejecutan el piloto automático ni reservan presupuesto.</p></section>';
    }
}
