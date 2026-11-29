<?php
declare(strict_types=1);
use Bakata\Core\Orders\WooExperimentSales;
if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES')!=='1'
    || !in_array(wp_parse_url(home_url(),PHP_URL_HOST),['localhost','127.0.0.1'],true)) {
    throw new RuntimeException('Synthetic fixture only.');
}
function sales_check(bool $ok): void { if (!$ok) { throw new RuntimeException('Sales fixture assertion failed.'); } }
function sales_reject(callable $fn): void { try { $fn(); } catch (RuntimeException $e) { return; } throw new RuntimeException('Unexpected sales export acceptance.'); }
$previous=get_current_user_id();
$admins=get_users(['role'=>'administrator','number'=>1,'fields'=>'ID']);
add_filter('pre_wp_mail','__return_true');
try {
    wp_set_current_user((int)$admins[0]);
    $product=new WC_Product_Simple();
    $product->set_name('CI sales product'); $product->set_status('draft'); $product->set_regular_price('90000');
    $pid=$product->save();
    $order=new WC_Order();
    $order->set_currency('COP'); $order->set_created_via('ci-fixture'); $order->set_date_created(time()-3*86400);
    $item=new WC_Order_Item_Product(); $item->set_product($product); $item->set_quantity(1);
    $item->set_subtotal('90000'); $item->set_total('90000'); $order->add_item($item);
    $order->calculate_totals(false); $order->set_status('completed'); $order->set_date_paid(time()-3*86400);
    $order->set_billing_email('synthetic@example.invalid'); $id=$order->save();
    $exporter=new WooExperimentSales();
    $key=str_repeat('x',32);
    $run=static fn(array $ids,int $productId,string $k) => $exporter->export($ids,$productId,'ci-store','product-a',
        'mapping','attribution',gmdate('Y-m-d',time()-4*86400),gmdate('Y-m-d',time()-86400),$k);
    $before=wc_get_order($id)->get_status();
    $data=$run([$id],$pid,$key);
    sales_check(count($data['orders'])===1 && $data['orders'][0]['total_minor']===9000000);
    sales_check($data['orders'][0]['order_ref']===$run([$id],$pid,$key)['orders'][0]['order_ref']);
    sales_check(!str_contains(json_encode($data,JSON_THROW_ON_ERROR),'synthetic@example.invalid'));
    sales_check($data['orders'][0]['paid_date_present']===true && $data['orders'][0]['refund_minor']===0);
    sales_reject(fn()=>$run([$id,$id],$pid,$key));
    sales_reject(fn()=>$run([$id],$pid+1,$key));
    sales_reject(fn()=>$run([$id],$pid,'short'));
    sales_check(wc_get_order($id)->get_status()===$before);
    wp_set_current_user(0); sales_reject(fn()=>$run([$id],$pid,$key));
} finally { wp_set_current_user($previous); }
echo "Woo sales export fixture passed.\n";
