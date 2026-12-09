<?php
declare(strict_types=1);

namespace Bakata\Core\Analytics;

final class WooTracker
{
    /** @var array<int,true> One event per order and request, whichever checkout fired. */
    private static array $placed = [];

    public static function register(): void
    {
        add_action('woocommerce_checkout_order_processed', [self::class, 'placed'], 10, 3);
        add_action('woocommerce_store_api_checkout_order_processed', [self::class, 'placedFromStoreApi'], 10, 1);
        add_action('woocommerce_order_status_refunded', [self::class, 'refunded']);
        add_action('woocommerce_order_status_completed', [self::class, 'delivered']);
    }
    private static function ref(): string { return bin2hex(random_bytes(16)); }
    private static function event(EventName $name, array $attrs, string $stableKey): void
    {
        // Commerce is authoritative, but external delivery is still consent/config gated.
        do_action('bakata_analytics_commerce_event', new Event($name, EventSource::Commerce, substr(hash('sha256', 'commerce|'.$stableKey), 0, 32), time(), $attrs));
    }
    public static function placed(int $orderId, mixed $posted, mixed $order): void
    {
        if (!is_object($order) || !method_exists($order, 'get_total') || isset(self::$placed[$orderId])) return;
        self::$placed[$orderId] = true;
        $total = (float)$order->get_total();
        self::event(EventName::OrderPlaced, ['transaction_ref'=>substr(hash('sha256', 'order|'.$orderId), 0, 32), 'currency'=>'COP', 'value_minor'=>max(0, (int)round($total * 100))], 'placed|'.$orderId);
    }
    /** Checkout Block/Store API fires a different hook and passes the WC_Order. */
    public static function placedFromStoreApi(mixed $order): void
    {
        if (is_object($order) && method_exists($order, 'get_id')) {
            self::placed((int)$order->get_id(), null, $order);
            return;
        }
        if (is_numeric($order) && function_exists('wc_get_order')) {
            $resolved = wc_get_order((int)$order);
            if ($resolved) self::placed((int)$order, null, $resolved);
        }
    }
    public static function refunded(int $orderId): void { self::status($orderId, EventName::Refund); }
    public static function delivered(int $orderId): void { self::status($orderId, EventName::OrderDelivered); }
    private static function status(int $orderId, EventName $name): void
    {
        if (!function_exists('wc_get_order')) return; $order = wc_get_order($orderId); if (!$order) return;
        self::event($name, ['transaction_ref'=>substr(hash('sha256', 'order|'.$orderId), 0, 32)] + ($name === EventName::Refund ? ['currency'=>'COP','value_minor'=>max(0,(int)round((float)$order->get_total()*100))] : []), $name->value.'|'.$orderId);
    }
}
