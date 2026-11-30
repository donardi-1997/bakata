<?php
declare(strict_types=1);
namespace Bakata\Core\Orders;

use RuntimeException;

/** Explicit operator-selected orders only. No customer fields, writes or network. */
final class WooExperimentSales
{
    private const MAX_ROWS=40;
    private static function ref(string $v): string {
        if (!preg_match('/\A[A-Za-z0-9._-]{1,128}\z/D',$v)) { throw new RuntimeException('Invalid review reference.'); }
        return $v;
    }
    private static function day(string $v): \DateTimeImmutable {
        $d=\DateTimeImmutable::createFromFormat('!Y-m-d',$v,new \DateTimeZone('UTC'));
        if ($d===false || $d->format('Y-m-d')!==$v || (int)$d->format('Y')<2000 || (int)$d->format('Y')>2099) { throw new RuntimeException('Invalid UTC date.'); }
        return $d;
    }
    private static function minor(mixed $value): int {
        if (!is_string($value) && !is_int($value)) { throw new RuntimeException('Expected exact decimal money.'); }
        if (!preg_match('/\A(0|[1-9][0-9]{0,10})(?:\.([0-9]{1,2}))?\z/D',(string)$value,$m)) { throw new RuntimeException('Unsupported decimal money.'); }
        $n=(int)$m[1]*100+(int)str_pad($m[2]??'',2,'0');
        if ($n>1000000000000) { throw new RuntimeException('Money exceeds bound.'); }
        return $n;
    }

    /** @param list<int> $orderIds Complete reviewed attribution set, not a search. */
    public function export(array $orderIds,int $wooProductId,string $storeRef,string $productRef,
                           string $mappingRef,string $attributionRef,string $startsOn,string $endsOn,
                           string $tokenKey): array {
        if (!function_exists('wc_get_order') || !current_user_can('manage_options')
            || !current_user_can('edit_shop_orders')) { throw new RuntimeException('Sales export requires administrator and order capability.'); }
        if (strlen($tokenKey)!==32 || $wooProductId<1 || !array_is_list($orderIds) || count($orderIds)>self::MAX_ROWS) {
            throw new RuntimeException('Invalid bounded sales export inputs.');
        }
        foreach ([$storeRef,$productRef,$mappingRef,$attributionRef] as $v) { self::ref($v); }
        $start=self::day($startsOn); $end=self::day($endsOn);
        $now=new \DateTimeImmutable('now',new \DateTimeZone('UTC'));
        if ($start>=$end || $start->diff($end)->days>90 || $end>$now) { throw new RuntimeException('Invalid or unfinished cohort window.'); }
        $seen=[]; $rows=[];
        foreach ($orderIds as $id) {
            if (!is_int($id) || $id<1 || isset($seen[$id]) || !current_user_can('edit_shop_order',$id)) { throw new RuntimeException('Invalid, duplicate or inaccessible order.'); }
            $seen[$id]=true;
            $o=wc_get_order($id);
            if (!$o instanceof \WC_Order || $o->get_type()!=='shop_order' || $o->get_currency()!=='COP') { throw new RuntimeException('Unsupported order or currency.'); }
            $created=$o->get_date_created();
            if (!$created || $created->getTimestamp()<$start->getTimestamp() || $created->getTimestamp()>=$end->getTimestamp()) { throw new RuntimeException('Order outside reviewed window.'); }
            $items=$o->get_items('line_item');
            if (count($items)!==1) { throw new RuntimeException('Only single-line single-unit orders supported.'); }
            $item=reset($items);
            if ((int)$item->get_product_id()!==$wooProductId || (int)$item->get_variation_id()!==0
                || !in_array($item->get_quantity(),[1,'1'],true)) { throw new RuntimeException('Order product or quantity requires review.'); }
            $status=$o->get_status();
            if (!in_array($status,['completed','refunded','failed','cancelled'],true)) { throw new RuntimeException('Order is not terminal for review.'); }
            $total=self::minor($o->get_total());
            // Sum refund records as exact decimals, not the float total_refunded accessor.
            $refund=0; $refunds=$o->get_refunds();
            if (count($refunds)>40) { throw new RuntimeException('Too many refunds for review.'); }
            foreach ($refunds as $r) { $refund+=self::minor($r->get_amount()); }
            if ($total===0 || $refund>$total) { throw new RuntimeException('Unsupported order money.'); }
            $rows[]=['order_ref'=>hash_hmac('sha256','bakata-sales-order-v1|'.$storeRef.'|'.$id,$tokenKey),
                     'placed_on'=>gmdate('Y-m-d',$created->getTimestamp()),'status'=>$status,
                     'paid_date_present'=>$o->get_date_paid()!==null,'total_minor'=>$total,'refund_minor'=>$refund];
        }
        usort($rows,static fn(array $a,array $b): int => strcmp($a['order_ref'],$b['order_ref']));
        return ['schema'=>'bakata-sales-orders-v1','currency'=>'COP','store_ref'=>$storeRef,
                'token_namespace'=>hash_hmac('sha256','bakata-sales-namespace-v1|'.$storeRef,$tokenKey),
                'product_ref'=>$productRef,'woo_product_id'=>(string)$wooProductId,'mapping_ref'=>$mappingRef,
                'attribution_ref'=>$attributionRef,'starts_on'=>$startsOn,'ends_on'=>$endsOn,
                'captured_at'=>$now->format('Y-m-d\TH:i:sP'),'orders'=>$rows];
    }
}
