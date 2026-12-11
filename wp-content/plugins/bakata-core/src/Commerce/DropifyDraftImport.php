<?php
declare(strict_types=1);

namespace Bakata\Core\Commerce;

/**
 * Operator-initiated local draft only. Does not register an endpoint, copy a
 * credential, publish, download remote images, or acknowledge imports to Dropi.
 */
final class DropifyDraftImport
{
    private static function text($value, int $limit=200): string
    {
        if (!is_scalar($value)) { throw new \RuntimeException('Invalid source text'); }
        $value = sanitize_text_field((string)$value);
        if ($value === '' || strlen($value)>$limit) { throw new \RuntimeException('Invalid source text'); }
        return $value;
    }

    private static function optionalText($value,int $limit=200): string
    {
        try { return self::text($value,$limit); }
        catch (\RuntimeException $e) { return ''; }
    }

    private static function sourceCategories(object $source): array
    {
        $names=[];
        foreach (array_slice((array)($source->categories??[]),0,100) as $cat) {
            $name=self::optionalText(is_object($cat)?($cat->name??null):$cat);
            if ($name!=='') { $names[$name]=$name; }
        }
        return array_values($names);
    }

    /**
     * Resolve unlabeled single-option variants from the declared parent
     * attribute or the consistent labels of other selected variants.
     * If all single options are unlabeled, preserve the original values
     * under the neutral local label Opción. Never guess multi-axis labels.
     */
    private static function singleOptionLabel(object $source,array $wanted): string
    {
        $labels=[]; $count=0;
        foreach ((array)($source->variations??[]) as $variant) {
            if (!is_object($variant) || !in_array(self::id($variant->id??''),$wanted,true)) { continue; }
            $attrs=(array)($variant->attribute_values??[]);
            if (count($attrs)!==1) { return ''; }
            $attr=reset($attrs);
            if (!is_object($attr)) { return ''; }
            $label=self::optionalText($attr->attribute_name??null,100);
            if ($label!=='') { $labels[$label]=$label; }
            ++$count;
        }
        if ($count!==count($wanted) || count($labels)>1) { return ''; }
        $declared=(array)($source->attributes??[]);
        if (count($declared)>1) { return ''; }
        if (count($declared)===1) {
            $attr=reset($declared);
            $name=self::optionalText(is_object($attr)?($attr->description??null):null,100);
            if ($name!=='') { $labels[$name]=$name; }
        }
        if (count($labels)>1) { return ''; }
        return $labels?reset($labels):'Opción';
    }

    private static function id($value): int
    {
        if (!is_scalar($value) || !preg_match('/\A[1-9][0-9]{0,11}\z/D', (string)$value)) {
            throw new \RuntimeException('Invalid source ID');
        }
        return (int)$value;
    }

    private static function price($value): string
    {
        if (!is_numeric($value) || !is_finite((float)$value) || (float)$value<0 || (float)$value>1000000000) {
            return '';
        }
        return wc_format_decimal($value);
    }

    private static function stock($value): ?int
    {
        if (is_string($value)) {
            if (strlen($value)>24 || !preg_match('/\A[0-9]+(?:\.0+)?\z/D',$value)) { return null; }
        } elseif (!is_int($value) && !is_float($value)) { return null; }
        $n=(float)$value;
        return is_finite($n) && $n>=0 && $n<=1000000000 && floor($n)===$n ? (int)$n : null;
    }

    /**
     * Provider-observed quantity, not a reservation or sellable local stock.
     * Dropify's simple catalog prefers warehouse rows; never sum that value
     * again with the direct total. Invalid/incomplete warehouse data is unknown.
     */
    private static function stockObservation(object $source,string $warehouseField): array
    {
        $unknown=['','unknown'];
        $direct=self::stock($source->stock??null);
        $warehouses=$source->$warehouseField??null;
        if ($warehouses===null || $warehouses===[]) {
            return $direct===null?$unknown:[(string)$direct,'direct'];
        }
        if (!is_array($warehouses) || !array_is_list($warehouses) || count($warehouses)>1000) {
            return $unknown;
        }
        $total=0; $seen=[];
        foreach ($warehouses as $row) {
            if (!is_object($row)) { return $unknown; }
            $quantity=self::stock($row->stock??null);
            if ($quantity===null || $quantity>1000000000-$total) { return $unknown; }
            if (isset($row->warehouse_id)) {
                $wid=$row->warehouse_id;
                if ((!is_int($wid) && !is_string($wid)) || !preg_match('/\A[1-9][0-9]{0,11}\z/D',(string)$wid)
                    || isset($seen[(string)$wid])) { return $unknown; }
                $seen[(string)$wid]=true;
            }
            $total+=$quantity;
        }
        return [(string)$total,'warehouse_sum'];
    }

    /** Build one complete observation before any local metadata is written. */
    public static function observationSnapshot(object $source,$parent,array $children,string $at): array
    {
        $parentId=self::id($parent->get_id());
        $sourceId=self::id($parent->get_meta('_bakata_dropi_source_id',true));
        $storeId=self::id($parent->get_meta('_bakata_dropi_store_id',true));
        $type=$parent->is_type('variable')?'VARIABLE':'SIMPLE';
        if (self::id($source->id??'')!==$sourceId || ($source->type??'')!==$type
            || self::text($source->sku??'',100)!==$parent->get_sku()
            || ($type==='SIMPLE' && $children) || ($type==='VARIABLE' && (!$children || count($children)>100))) {
            throw new \RuntimeException('Observation identity mismatch');
        }
        $row=static function($product,object $item,int $remoteId,string $field,string $type) use($at): array {
            [$stock,$basis]=$type==='VARIABLE'?['','variant_only']:self::stockObservation($item,$field);
            return [
                'source_id'=>(string)$remoteId,'sku'=>$product->get_sku(),
                'observed_price'=>self::price($item->sale_price??null),
                'suggested_price'=>self::price($item->suggested_price??null),
                'observed_stock'=>$stock,'observed_stock_basis'=>$basis,'observed_at'=>$at,
            ];
        };
        $rows=[$parentId=>$row($parent,$source,$sourceId,'warehouse_product',$type)];
        if ($type==='VARIABLE') {
            $wanted=[];
            foreach ($children as $child) {
                if (!$child || !$child->is_type('variation') || (int)$child->get_parent_id()!==$parentId
                    || $child->get_status()!=='private' || $child->is_purchasable()) {
                    throw new \RuntimeException('Observation child not eligible');
                }
                $vid=self::id($child->get_meta('_bakata_dropi_variation_id',true));
                if (isset($wanted[$vid])) { throw new \RuntimeException('Duplicate local mapping'); }
                $wanted[$vid]=$child;
            }
            foreach ((array)($source->variations??[]) as $variant) {
                if (!is_object($variant)) { throw new \RuntimeException('Invalid variant observation'); }
                $vid=self::id($variant->id??'');
                if (!isset($wanted[$vid])) { continue; }
                $child=$wanted[$vid]; $localId=self::id($child->get_id());
                if (isset($rows[$localId]) || self::text($variant->sku??'',100)!==$child->get_sku()) {
                    throw new \RuntimeException('Observation variant identity mismatch');
                }
                // Compare named axes exactly, including single-option fallback.
                $remoteValues=[];
                $attrs=(array)($variant->attribute_values??[]);
                $localValues=$child->get_attributes('edit');
                foreach ($attrs as $attr) {
                    if (!is_object($attr)) { throw new \RuntimeException('Invalid variant attribute'); }
                    $label=self::optionalText($attr->attribute_name??null,100);
                    $slug=$label!==''?sanitize_title($label):'';
                    if ($slug==='' && count($attrs)===1 && count($localValues)===1) {
                        $slug=(string)array_key_first($localValues);
                    }
                    if ($slug==='' || isset($remoteValues[$slug])) {
                        throw new \RuntimeException('Invalid variant attribute name');
                    }
                    $remoteValues[$slug]=self::text($attr->value??'',100);
                }
                ksort($remoteValues); ksort($localValues);
                if (!$remoteValues || $remoteValues!==$localValues) {
                    throw new \RuntimeException('Observation variant options changed');
                }
                $rows[$localId]=$row($child,$variant,$vid,'warehouse_product_variation','VARIATION');
            }
            if (count($rows)!==count($wanted)+1) { throw new \RuntimeException('Observation missing variant'); }
        }
        return ['version'=>1,'product_id'=>$parentId,'source_id'=>(string)$sourceId,'store_id'=>(string)$storeId,'observed_at'=>$at,'rows'=>$rows];
    }

    private static function inert(\WC_Product $p): void
    {
        $p->set_regular_price('');
        $p->set_sale_price('');
        $p->set_price('');
        $p->set_manage_stock(true);
        $p->set_stock_quantity(0);
        $p->set_stock_status('outofstock');
        $p->set_backorders('no');
    }

    public static function imageReferences(object $source): array
    {
        $out=[];
        foreach (['gallery','photos'] as $field) {
            foreach (array_slice((array)($source->$field ?? []),0,20) as $photo) {
                if (!is_object($photo)) { continue; }
                $cdn=is_string($photo->urlS3 ?? null) && $photo->urlS3!=='';
                $path=$cdn?$photo->urlS3:($photo->url ?? '');
                if (!is_string($path) || $path==='' || strlen($path)>1024) { continue; }
                $host=$cdn?'d39ru7awumhhs2.cloudfront.net':'api.dropi.co';
                if (str_starts_with($path,'https://')) {
                    $parts=parse_url($path);
                    if (!is_array($parts) || ($parts['host'] ?? '')!==$host
                        || isset($parts['user'],$parts['pass']) || isset($parts['user']) || isset($parts['pass'])
                        || isset($parts['query']) || isset($parts['fragment']) || isset($parts['port'])) { continue; }
                    $path=$parts['path'] ?? '';
                }
                $path=rawurldecode($path);
                if ($path==='' || str_starts_with($path,'//') || preg_match('/[\x00-\x1f\x7f\\\\?#:]/',$path)) { continue; }
                $segments=explode('/',ltrim($path,'/'));
                if (in_array('..',$segments,true) || in_array('.',$segments,true) || in_array('',$segments,true)) { continue; }
                $url='https://'.$host.'/'.implode('/',array_map('rawurlencode',$segments));
                $out[$url]=$url;
                if (count($out)>=20) { return array_values($out); }
            }
        }
        return array_values($out);
    }

    /**
     * Caller holds the per-store/product database lock. Only a completed
     * receipt for a trashed or absent product can be retired. Never expire
     * pending/ambiguous imports automatically.
     */
    private static function retireDeletedReceipt(string $receipt,int $sid,int $id): void
    {
        global $wpdb;
        $r=get_option($receipt,null);
        if ($r===null) { return; }
        if (!is_array($r) || ($r['state']??null)!=='succeeded'
            || self::id($r['store_id']??'')!==$sid || self::id($r['source_id']??'')!==$id) {
            throw new \RuntimeException('Import receipt pending or invalid');
        }
        $previous=self::id($r['product_id']??'');
        // A failed DB lookup must not be mistaken for permanent deletion.
        $post=$wpdb->get_row($wpdb->prepare("SELECT ID, post_type, post_status FROM {$wpdb->posts} WHERE ID=%d",$previous));
        if ($wpdb->last_error) { throw new \RuntimeException('Previous product lookup failed'); }
        if ($post!==null) {
            if ((int)$post->ID!==$previous || $post->post_type!=='product' || $post->post_status!=='trash'
                || (string)get_post_meta($previous,'_bakata_dropi_source_id',true)!==(string)$id
                || (string)get_post_meta($previous,'_bakata_dropi_store_id',true)!==(string)$sid) {
                throw new \RuntimeException('Existing product or identity mismatch');
            }
        }
        $archive='bk_dropify_archived_receipt_'.$sid.'_'.$id.'_'.$previous;
        if (!add_option($archive,$r,'',false) && get_option($archive,null)!==$r) {
            throw new \RuntimeException('Cannot archive prior receipt');
        }
        if (get_option($receipt,null)!==$r || !delete_option($receipt) || get_option($receipt,null)!==null) {
            throw new \RuntimeException('Cannot retire prior receipt');
        }
    }

    private static function requireNoActiveSource(int $sid,int $id): void
    {
        global $wpdb;
        $count=$wpdb->get_var($wpdb->prepare(
            "SELECT COUNT(DISTINCT p.ID) FROM {$wpdb->posts} p
             JOIN {$wpdb->postmeta} s ON s.post_id=p.ID AND s.meta_key=%s AND s.meta_value=%s
             JOIN {$wpdb->postmeta} i ON i.post_id=p.ID AND i.meta_key=%s AND i.meta_value=%s
             WHERE p.post_type='product' AND p.post_status<>'trash'",
            '_bakata_dropi_store_id',(string)$sid,'_bakata_dropi_source_id',(string)$id));
        if ($wpdb->last_error || $count===null || (string)$count!=='0') {
            throw new \RuntimeException('Active source exists or cannot be verified');
        }
    }

    private static function matchesVariation($stored,int $parent,int $sourceId,string $sku,array $values): bool
    {
        $attrs=$stored->get_attributes('edit');
        ksort($attrs);
        ksort($values);
        return $stored->is_type('variation')
            && (int)$stored->get_parent_id('edit')===$parent
            && $stored->get_status('edit')==='private'
            && $stored->get_sku('edit')===$sku
            && (string)$stored->get_meta('_bakata_dropi_variation_id',true,'edit')===(string)$sourceId
            && $attrs===$values
            && !$stored->is_purchasable()
            && $stored->get_price('edit')===''
            && (int)$stored->get_stock_quantity('edit')===0;
    }

    /** Only fixed, reviewed messages may reach the administrator. */
    private static function rejectionReason(\Throwable $e): string
    {
        if (get_class($e)!==\RuntimeException::class) {
            return 'Error interno de importación (D00).';
        }
        return [
            'Invalid source text'=>'Datos de texto del proveedor inválidos (D01).',
            'Invalid source ID'=>'Identificador de producto o variante inválido (D02).',
            'Import receipt pending or invalid'=>'Existe una importación pendiente o inválida (D03).',
            'Previous product lookup failed'=>'No se pudo comprobar el producto anterior (D04).',
            'Existing product or identity mismatch'=>'El producto anterior existe o no coincide (D05).',
            'Cannot archive prior receipt'=>'No se pudo archivar el registro anterior (D06).',
            'Cannot retire prior receipt'=>'No se pudo liberar el registro anterior (D07).',
            'Active source exists or cannot be verified'=>'El producto ya existe o no se pudo comprobar (D08).',
            'Use authenticated single NEW import; no sync or bulk import.'=>'Selecciona Crear nuevo producto y verifica la sesión (D09).',
            'Existing variation mapping denied'=>'No se admite vincular variantes existentes en esta importación (D10).',
            'Store mismatch'=>'La tienda seleccionada no coincide (D11).',
            'Import already running'=>'Ya hay una importación en curso (D12).',
            'Local draft containment not ready'=>'La preparación de borradores no está disponible (D13).',
            'Provider detail unavailable'=>'No se pudo consultar el detalle del proveedor (D14).',
            'Parent SKU missing or invalid'=>'El SKU del producto padre falta o es inválido (D15).',
            'Unsupported product type'=>'Tipo de producto no compatible (D16).',
            'Parent SKU already exists locally'=>'El SKU del producto padre ya existe en WooCommerce (D17).',
            'Invalid description'=>'Descripción del proveedor inválida (D18).',
            'Select 1–100 variants'=>'Selecciona entre 1 y 100 variantes (D19).',
            'Duplicate selection'=>'Hay variantes seleccionadas más de una vez (D20).',
            'Duplicate provider variant'=>'Identificador de variante duplicado en Dropi (D21).',
            'Variation SKU missing or invalid'=>'Una variante tiene SKU vacío o inválido en Dropi (D22).',
            'Variation SKU equals parent'=>'Una variante comparte el SKU del producto padre (D23).',
            'Duplicate provider variation SKU'=>'Dos variantes comparten un mismo SKU en Dropi (D24).',
            'Variation SKU already exists locally'=>'El SKU de una variante ya existe en WooCommerce (D25).',
            'Ambiguous variation attributes'=>'Los atributos de una variante son ambiguos (D26).',
            'Missing variation attributes'=>'Una variante no tiene atributos (D27).',
            'Duplicate variation attributes'=>'Dos variantes tienen atributos idénticos (D28).',
            'Unknown selected variation'=>'Una variante seleccionada no aparece en el detalle de Dropi (D29).',
            'Incomplete variation attributes'=>'Una variante tiene atributos incompletos (D30).',
            'Simple product has no variants'=>'El producto simple no admite variantes (D31).',
            'Cannot reserve import'=>'No se pudo reservar la importación (D32).',
            'Invalid store name'=>'Nombre de tienda inválido (D33).',
            'Invalid product name'=>'Nombre de producto inválido (D34).',
            'Invalid variation attribute name'=>'Falta el nombre de un atributo y no se puede determinar con certeza (D35).',
            'Invalid variation attribute value'=>'Una variante tiene un valor de atributo vacío o inválido (D36).',
        ][$e->getMessage()]??'Error interno de importación (D00).';
    }

    public static function create($model,$product,$store,$action,$selected,$existing,$chosen,$saveImages=false): array
    {
        $lock = null;
        $created = 0;
        $reserved = false;
        global $wpdb;
        try {
            $nonce = $_REQUEST['_wpnonce'] ?? '';
            if (!wp_doing_ajax() || ($_SERVER['REQUEST_METHOD'] ?? '')!=='POST'
                || !current_user_can('manage_woocommerce') || !current_user_can('edit_products')
                || !is_string($nonce) || !wp_verify_nonce($nonce,'sp_import_product')
                || $action!=='NEW' || !empty($existing)
                || self::id($_REQUEST['product'] ?? '')!==self::id($product)
                || !is_array($store) || count($store)!==1 || !is_object($store[0])) {
                throw new \RuntimeException('Use authenticated single NEW import; no sync or bulk import.');
            }
            foreach ((array)$chosen as $choice) {
                foreach ((array)$choice as $target) {
                    if ($target!==null && $target!=='') { throw new \RuntimeException('Existing variation mapping denied'); }
                }
            }
            $id=self::id($product);
            $sid=self::id($store[0]->id ?? '');
            if ($sid!==self::id($_REQUEST['store'] ?? '')) { throw new \RuntimeException('Store mismatch'); }
            try { $storeName=self::text($store[0]->store ?? ''); }
            catch (\RuntimeException $e) { throw new \RuntimeException('Invalid store name'); }
            $lock='bk_draft_'.substr(hash('sha256',DB_NAME.':'.$wpdb->prefix.':'.$sid.':'.$id),0,48);
            if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,0)',$lock))!=='1') {
                $lock=null; throw new \RuntimeException('Import already running');
            }
            $active=$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM {$wpdb->prefix}wc_webhooks WHERE status=%s",'active'));
            if ($wpdb->last_error || $active===null || (int)$active!==0
                || !defined('DISABLE_WP_CRON') || !DISABLE_WP_CRON
                || apply_filters('action_scheduler_allow_async_request_runner',true)) {
                throw new \RuntimeException('Local draft containment not ready');
            }
            $receipt='bk_dropify_draft_'.$sid.'_'.$id;
            self::requireNoActiveSource($sid,$id);
            self::retireDeletedReceipt($receipt,$sid,$id);
            $source=$model->getProduct($id,$store[0]->token);
            if (!is_object($source) || self::id($source->id ?? '')!==$id) { throw new \RuntimeException('Provider detail unavailable'); }
            try { $name=self::text($source->name ?? ''); }
            catch (\RuntimeException $e) { throw new \RuntimeException('Invalid product name'); }
            try { $sku=self::text($source->sku ?? '',100); }
            catch (\RuntimeException $e) { throw new \RuntimeException('Parent SKU missing or invalid'); }
            $type=$source->type ?? '';
            if (!in_array($type,['SIMPLE','VARIABLE'],true)) { throw new \RuntimeException('Unsupported product type'); }
            if (wc_get_product_id_by_sku($sku)) { throw new \RuntimeException('Parent SKU already exists locally'); }
            $description=$source->description ?? '';
            if (!is_string($description) || strlen($description)>200000) { throw new \RuntimeException('Invalid description'); }
            $categories=self::sourceCategories($source);
            $photoUrls=self::imageReferences($source);
            $rows=[]; $attributes=[]; $seen=[]; $tuples=[];
            if ($type==='VARIABLE') {
                if (!is_array($selected) || count($selected)<1 || count($selected)>100) { throw new \RuntimeException('Select 1–100 variants'); }
                $wanted=array_map([self::class,'id'],$selected);
                if (count(array_unique($wanted))!==count($wanted)) { throw new \RuntimeException('Duplicate selection'); }
                $singleLabel=self::singleOptionLabel($source,$wanted);
                foreach ((array)($source->variations ?? []) as $variant) {
                    $vid=self::id($variant->id ?? '');
                    if (!in_array($vid,$wanted,true)) { continue; }
                    if (isset($rows[$vid])) { throw new \RuntimeException('Duplicate provider variant'); }
                    try { $vsku=self::text($variant->sku ?? '',100); }
                    catch (\RuntimeException $e) { throw new \RuntimeException('Variation SKU missing or invalid'); }
                    $key=strtolower($vsku);
                    if ($key===strtolower($sku)) { throw new \RuntimeException('Variation SKU equals parent'); }
                    if (isset($seen[$key])) { throw new \RuntimeException('Duplicate provider variation SKU'); }
                    if (wc_get_product_id_by_sku($vsku)) { throw new \RuntimeException('Variation SKU already exists locally'); }
                    $seen[$key]=true; $values=[];
                    foreach ((array)($variant->attribute_values ?? []) as $attr) {
                        $label=self::optionalText($attr->attribute_name??null,100);
                        if ($label==='') { $label=$singleLabel; }
                        if ($label==='') { throw new \RuntimeException('Invalid variation attribute name'); }
                        $slug=sanitize_title($label);
                        $value=self::optionalText($attr->value??null,100);
                        if ($value==='') { throw new \RuntimeException('Invalid variation attribute value'); }
                        if (!$slug || isset($values[$slug]) || (isset($attributes[$slug]) && $attributes[$slug]['name']!==$label)) {
                            throw new \RuntimeException('Ambiguous variation attributes');
                        }
                        $values[$slug]=$value;
                        $attributes[$slug]['name']=$label;
                        $attributes[$slug]['options'][$value]=$value;
                    }
                    if (!$values) { throw new \RuntimeException('Missing variation attributes'); }
                    ksort($values);
                    $tuple=wp_json_encode($values);
                    if (isset($tuples[$tuple])) { throw new \RuntimeException('Duplicate variation attributes'); }
                    $tuples[$tuple]=true;
                    [$stock,$stockBasis]=self::stockObservation($variant,'warehouse_product_variation');
                    $rows[$vid]=[$vsku,$values,self::price($variant->suggested_price ?? null),$stock,$stockBasis,self::price($variant->sale_price ?? null)];
                }
                if (count($rows)!==count($wanted)) { throw new \RuntimeException('Unknown selected variation'); }
                foreach ($rows as $row) {
                    if (count($row[1])!==count($attributes)) { throw new \RuntimeException('Incomplete variation attributes'); }
                }
            } elseif (!empty($selected)) { throw new \RuntimeException('Simple product has no variants'); }
            if (!add_option($receipt,['state'=>'pending','source_id'=>$id,'store_id'=>$sid],'',false)) {
                throw new \RuntimeException('Cannot reserve import');
            }
            $reserved=true;
            // Deny additional WordPress HTTP I/O for this request after detail retrieval.
            add_filter('pre_http_request',static fn()=>new \WP_Error('bakata_draft_local_only','Draft creation is local only.'),PHP_INT_MAX,3);
            $p=$type==='VARIABLE'?new \WC_Product_Variable():new \WC_Product_Simple();
            $p->set_name($name); $p->set_sku($sku);
            $p->set_description(wp_kses_post($description));
            $p->set_status('draft'); $p->set_catalog_visibility('hidden');
            self::inert($p);
            $p->update_meta_data('_bakata_dropi_source_id',(string)$id);
            $p->update_meta_data('_bakata_dropi_store_id',(string)$sid);
            $p->update_meta_data('_bakata_dropi_store',$storeName);
            $p->update_meta_data('_bakata_dropi_observed_price',self::price($source->sale_price ?? null));
            $p->update_meta_data('_bakata_dropi_suggested_price',self::price($source->suggested_price ?? null));
            [$observedStock,$stockBasis]=$type==='SIMPLE'?self::stockObservation($source,'warehouse_product'):['','variant_only'];
            $p->update_meta_data('_bakata_dropi_observed_stock',$observedStock);
            $p->update_meta_data('_bakata_dropi_observed_stock_basis',$stockBasis);
            $p->update_meta_data('_bakata_dropi_source_categories',wp_json_encode($categories));
            require_once __DIR__.'/DropifyDraftCategories.php';
            $categoryIds=DropifyDraftCategories::resolve($categories);
            if ($categoryIds) { $p->set_category_ids($categoryIds); }
            $p->update_meta_data('_bakata_dropi_photo_urls',wp_json_encode($photoUrls));
            $p->update_meta_data('_bakata_dropi_observed_at',gmdate(DATE_ATOM));
            if ($attributes) {
                $wcAttrs=[]; $pos=0;
                foreach ($attributes as $attr) {
                    $a=new \WC_Product_Attribute(); $a->set_id(0); $a->set_name($attr['name']);
                    $a->set_options(array_values($attr['options'])); $a->set_position($pos++);
                    $a->set_visible(true); $a->set_variation(true); $wcAttrs[]=$a;
                }
                $p->set_attributes($wcAttrs);
            }
            $created=(int)$p->save();
            if ($created<1) { throw new \RuntimeException('Draft save failed'); }
            foreach ($rows as $vid=>[$vsku,$values,$price,$stock,$stockBasis,$providerPrice]) {
                $v=new \WC_Product_Variation(); $v->set_parent_id($created); $v->set_sku($vsku);
                $v->set_status('private'); $v->set_attributes($values); self::inert($v);
                $v->update_meta_data('_bakata_dropi_variation_id',(string)$vid);
                $v->update_meta_data('_bakata_dropi_suggested_price',$price);
                $v->update_meta_data('_bakata_dropi_observed_price',$providerPrice);
                $v->update_meta_data('_bakata_dropi_observed_stock',$stock);
                $v->update_meta_data('_bakata_dropi_observed_stock_basis',$stockBasis);
                $v->update_meta_data('_bakata_dropi_observed_at',$p->get_meta('_bakata_dropi_observed_at'));
                $child=(int)$v->save(); $stored=wc_get_product($child);
                if (!$stored || !self::matchesVariation($stored,$created,$vid,$vsku,$values)) {
                    throw new \RuntimeException('Variation requires manual review');
                }
            }
            $q=wc_get_product($created);
            if (!$q || $q->get_status()!=='draft' || $q->get_catalog_visibility()!=='hidden'
                || $q->is_purchasable() || $q->get_price()!=='' || (int)$q->get_stock_quantity()!==0
                || $q->get_meta('_dropi_token') || $q->get_meta('_dropi_product')) {
                throw new \RuntimeException('Draft requires manual review');
            }
            if ($categoryIds && array_diff($categoryIds,array_map('intval',$q->get_category_ids('edit')))) {
                throw new \RuntimeException('Assigned categories require review');
            }
            if (!update_option($receipt,['state'=>'succeeded','product_id'=>$created,'source_id'=>$id,'store_id'=>$sid],false)) {
                throw new \RuntimeException('Receipt requires manual review');
            }
            $message='Borrador local #'.$created.' creado.';
            $message.=$categoryIds?' Categorías: '.count($categoryIds).'.':' Categoría pendiente de revisión.';
            if ($rows) { $message.=' Variantes: '.count($rows).'.'; }
            if ($saveImages===true || $saveImages==='true') {
                try {
                    require_once __DIR__.'/DropifyDraftMedia.php';
                    $media=DropifyDraftMedia::load($created,$photoUrls);
                    $message.=' Imágenes: '.$media['loaded'].'/'.$media['total'].'.';
                } catch (\Throwable $e) { $message.=' Imágenes pendientes de revisión.'; }
            }
            return ['success'=>true,'message'=>$message.' No se notificó a Dropi.'];
        } catch (\Throwable $e) {
            // No raw provider payloads or transport exceptions in logs/responses.
            return ['success'=>false,'message'=>$reserved?'Importación reservada; revisar borrador y no repetir. ID: '.$created:'Importación rechazada: '.self::rejectionReason($e)];
        } finally {
            if ($lock!==null) { $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$lock)); }
        }
    }
}
