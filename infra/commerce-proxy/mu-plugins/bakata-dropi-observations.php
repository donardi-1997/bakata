<?php
/**
 * Plugin Name: Bakatá Dropi — observaciones comerciales
 * Description: Read-only provider observations in the existing product editor.
 */
defined('ABSPATH') || exit;

function bakata_dropi_observation_value($product,string $key): string {
    $value=$product->get_meta('_bakata_dropi_'.$key,true);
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

function bakata_dropi_observation_row($p): array {
    $basis=bakata_dropi_observation_value($p,'observed_stock_basis');
    $labels=['direct'=>'Directo','warehouse_sum'=>'Por bodegas','variant_only'=>'Por variante','unknown'=>'Desconocido'];
    return [
        bakata_dropi_observation_value($p,'observed_price'),
        bakata_dropi_observation_value($p,'suggested_price'),
        bakata_dropi_observation_value($p,'observed_stock'),
        $labels[$basis]??'Sin dato',
        bakata_dropi_observation_value($p,'observed_at'),
    ];
}

function bakata_dropi_render_observations($post): void {
    $p=bakata_dropi_observation_product((int)$post->ID);
    if (!$p) { return; }
    $headers=['Precio proveedor informado','Precio sugerido','Stock observado','Origen del stock','Fecha UTC'];
    echo '<p>Datos de la última importación, no cotización actual, reserva de inventario ni precio de venta activo. Los importes no incluyen necesariamente flete, comisión o impuestos.</p>';
    echo '<p><strong>Producto Dropi:</strong> '.esc_html(bakata_dropi_observation_value($p,'source_id')).'</p>';
    echo '<table class="widefat striped"><thead><tr><th>Producto / SKU</th>';
    foreach ($headers as $label) echo '<th>'.esc_html($label).'</th>';
    echo '</tr></thead><tbody>';
    $render=static function($item,string $label): void {
        echo '<tr><td>'.esc_html($label).'</td>';
        foreach (bakata_dropi_observation_row($item) as $value) echo '<td>'.esc_html($value).'</td>';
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
    echo '</tbody></table><p>Para cotizar transporte y calcular el margen, confirmar costo individual, medidas del paquete, origen, destino y condiciones de Dropi. No se sustituye un dato desconocido por cero.</p>';
}

add_action('add_meta_boxes_product',static function($post): void {
    if (bakata_dropi_observation_product((int)$post->ID)) {
        add_meta_box('bakata-dropi-observations','Bakatá — datos del proveedor', 'bakata_dropi_render_observations','product','normal','default');
    }
});
