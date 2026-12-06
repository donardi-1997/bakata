<?php
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES')!=='1'
 || !in_array(wp_parse_url(home_url(),PHP_URL_HOST),['localhost','127.0.0.1'],true)) throw new RuntimeException('CI only');
$panel=\Bakata\Core\Intelligence\VisibleCatalogPanel::class;
global $wpdb;
$table=$wpdb->prefix.'bakata_visible_catalog';
if ($wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s',$wpdb->esc_like($table)))!==null) throw new RuntimeException('Fixture table already exists');
$before=wp_count_posts('product');
$orders=count(wc_get_orders(['limit'=>10,'return'=>'ids']));
$now=time();
$at=gmdate('Y-m-d\TH:i:s',$now).'.000Z';
$row=['external_id'=>'96','sku'=>'025216','title'=>'Producto á','display_price'=>'7.000','suggested_price'=>'17.000','display_stock'=>'0','category'=>'Otro','warehouse'=>'Bodega','store'=>'Tienda'];
$data=['schema'=>'bakata-dropify-visible-v1','captured_at'=>$at,'rows'=>[$row]];
$decode=static fn($d)=>$panel::decode(json_encode($d,JSON_THROW_ON_ERROR),$now);
$ck=static function(bool $ok):void {if(!$ok) throw new RuntimeException('Persistence assertion');};
$first=$decode($data);
$ck($panel::persist($first,1)===['inserted'=>1,'replayed'=>0]);
$ck($panel::persist($first,1)===['inserted'=>0,'replayed'=>1]);
$changed=$data;$changed['captured_at']=gmdate('Y-m-d\TH:i:s',$now+1).'.000Z';$changed['rows'][0]['display_price']='8.000';
$ck($panel::persist($decode($changed),1)===['inserted'=>1,'replayed'=>0]);
$conflict=$data;$conflict['rows'][0]['display_price']='9.000';
$newRow=$row;$newRow['external_id']='97';array_unshift($conflict['rows'],$newRow);
try {$panel::persist($decode($conflict),1);throw new RuntimeException('Conflict accepted');} catch(InvalidArgumentException) {}
$ck((int)$wpdb->get_var("SELECT COUNT(*) FROM $table")===2);
$ck((int)$wpdb->get_var("SELECT COUNT(DISTINCT identity) FROM $table")===1);
$last=$wpdb->get_var("SELECT payload FROM $table ORDER BY observed_at DESC LIMIT 1");
$ck(json_decode($last,true)['display_price']===8000);
$ck((array)wp_count_posts('product')===(array)$before && count(wc_get_orders(['limit'=>10,'return'=>'ids']))===$orders);
echo "Visible catalog persistence, replay, conflict rollback and WooCommerce invariants PASS\n";
