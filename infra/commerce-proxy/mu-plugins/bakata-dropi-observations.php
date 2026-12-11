<?php
/**
 * Plugin Name: Bakatá Dropi — observaciones comerciales
 * Description: Read-only provider observations in the existing product editor.
 */
defined('ABSPATH') || exit;

function bakata_dropi_observation_value($product,string $key,?array $row=null): string {
    $value=$row!==null?($row[$key]??null):$product->get_meta('_bakata_dropi_'.$key,true);
    if (!is_string($value) && !is_int($value) && !is_float($value)) { return 'Sin dato'; }
    return (string)$value===''?'Sin dato':(string)$value;
}

function bakata_dropi_observation_product(int $id) {
    if ($id<1 || !current_user_can('manage_woocommerce') || !current_user_can('edit_post',$id)) { return null; }
    $p=wc_get_product($id);
    if (!$p || !$p->is_type(['simple','variable'])) { return null; }
    $source=(string)$p->get_meta('_bakata_dropi_source_id',true);
    $store=(string)$p->get_meta('_bakata_dropi_store_id',true);
    if (!preg_match('/\A[1-9][0-9]{0,11}\z/D',$source) || !preg_match('/\A[1-9][0-9]{0,11}\z/D',$store)) { return null; }
    $r=get_option('bk_dropify_draft_'.$store.'_'.$source,null);
    if (!is_array($r) || ($r['state']??null)!=='succeeded' || (int)($r['product_id']??0)!==$id
        || (string)($r['source_id']??'')!==$source || (string)($r['store_id']??'')!==$store) { return null; }
    return $p;
}

function bakata_dropi_observation_row($p,?array $row=null): array {
    $basis=bakata_dropi_observation_value($p,'observed_stock_basis',$row);
    $labels=['direct'=>'Directo','warehouse_sum'=>'Por bodegas','variant_only'=>'Por variante','unknown'=>'Desconocido'];
    return [
        bakata_dropi_observation_value($p,'observed_price',$row),
        bakata_dropi_observation_value($p,'suggested_price',$row),
        bakata_dropi_observation_value($p,'observed_stock',$row),
        $labels[$basis]??'Sin dato',
        bakata_dropi_observation_value($p,'observed_at',$row),
    ];
}

function bakata_dropi_observation_snapshot($p): ?array {
    $s=$p->get_meta('_bakata_dropi_observation_snapshot',true);
    if (!is_array($s) || ($s['version']??null)!==1 || (int)($s['product_id']??0)!==(int)$p->get_id()
        || ($s['source_id']??null)!==(string)$p->get_meta('_bakata_dropi_source_id',true)
        || ($s['store_id']??null)!==(string)$p->get_meta('_bakata_dropi_store_id',true)
        || !is_array($s['rows']??null)) { return null; }
    return $s;
}

function bakata_dropi_observation_snapshot_row($p,?array $snapshot): ?array {
    if ($snapshot===null) { return null; }
    $row=$snapshot['rows'][(int)$p->get_id()]??null;
    $key=$p->is_type('variation')?'_bakata_dropi_variation_id':'_bakata_dropi_source_id';
    if (!is_array($row) || ($row['source_id']??null)!==(string)$p->get_meta($key,true)
        || ($row['sku']??null)!==$p->get_sku() || ($row['observed_at']??null)!==($snapshot['observed_at']??null)) {
        return []; // An invalid row is unknown, not a fallback to old values.
    }
    return $row;
}

/** Informational freshness only: no commercial availability decision. */
function bakata_dropi_observation_freshness(string $at,int $now): string {
    if (!preg_match('/\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+00:00\z/D',$at)) {
        return 'Fecha desconocida';
    }
    $date=DateTimeImmutable::createFromFormat(DATE_ATOM,$at);
    if (!$date || $date->format(DATE_ATOM)!==$at) { return 'Fecha desconocida'; }
    $age=$now-$date->getTimestamp();
    if ($age<0) { return 'Fecha inválida'; }
    return $age>=1800?'Desactualizado (30 min o más)':'Consulta reciente (menos de 30 min)';
}

function bakata_dropi_render_observations($post): void {
    $p=bakata_dropi_observation_product((int)$post->ID);
    if (!$p) { return; }
    $snapshot=bakata_dropi_observation_snapshot($p);
    $headers=['Precio proveedor informado','Precio sugerido','Stock observado','Origen del stock','Fecha UTC','Antigüedad'];
    $now=time();
    echo '<p>Datos de la última observación guardada, no cotización actual, reserva de inventario ni precio de venta activo. Los importes no incluyen necesariamente flete, comisión o impuestos.</p>';
    echo '<p><strong>Producto Dropi:</strong> '.esc_html(bakata_dropi_observation_value($p,'source_id')).'</p>';
    echo '<table class="widefat striped"><thead><tr><th>Producto / SKU</th>';
    foreach ($headers as $label) echo '<th>'.esc_html($label).'</th>';
    echo '</tr></thead><tbody>';
    $render=static function($item,string $label) use($snapshot,$now): void {
        echo '<tr><td>'.esc_html($label).'</td>';
        $values=bakata_dropi_observation_row($item,bakata_dropi_observation_snapshot_row($item,$snapshot));
        foreach ($values as $value) echo '<td>'.esc_html($value).'</td>';
        echo '<td>'.esc_html(bakata_dropi_observation_freshness($values[4],$now)).'</td>';
        echo '</tr>';
    };
    $render($p,'Padre — '.$p->get_sku());
    if ($p->is_type('variable')) {
        foreach (array_slice($p->get_children(),0,100) as $childId) {
            if (!current_user_can('edit_post',(int)$childId)) { continue; }
            $v=wc_get_product($childId);
            if (!$v || !$v->is_type('variation') || (int)$v->get_parent_id()!==(int)$p->get_id()
                || !preg_match('/\A[1-9][0-9]{0,11}\z/D',(string)$v->get_meta('_bakata_dropi_variation_id',true))) { continue; }
            $render($v,implode(' / ',array_map('strval',$v->get_attributes())).' — '.$v->get_sku());
        }
    }
    echo '</tbody></table><p>Para cotizar transporte y calcular el margen, confirmar costo individual, medidas del paquete, origen, destino y condiciones de Dropi. No se sustituye un dato desconocido por cero. Guardar borrador solicita una nueva observación; verifica que la fecha UTC cambie. Si no cambia, no se confirmó la actualización. La marca de 30 minutos solo indica antigüedad; una consulta reciente no garantiza disponibilidad. No hay actualización periódica activa.</p>';
}

add_action('add_meta_boxes_product',static function($post): void {
    if (bakata_dropi_observation_product((int)$post->ID)) {
        add_meta_box('bakata-dropi-observations','Bakatá — datos del proveedor', 'bakata_dropi_render_observations','product','normal','default');
    }
});
