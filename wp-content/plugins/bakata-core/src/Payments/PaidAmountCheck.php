<?php
declare(strict_types=1);

namespace Bakata\Core\Payments;

/**
 * A Mercado Pago order never becomes paid by itself for less than its total.
 *
 * Plugin 8.11.0 marks an order paid when a payment notification says "approved": it re-reads the payment
 * with the seller token, but never compares the approved amount with the order total (the merchant-order
 * IPN path does, the payment webhook path does not). Its approved flow calls payment_complete() and then
 * update_status('processing'). WooCommerce 11.3.1 payment_complete() sets the paid date before it saves and
 * fires woocommerce_payment_complete after the save, and set_status() reads the status filter too (to decide
 * the paid date), also in an administrator's manual update. So this class works at three points:
 *
 * 1. woocommerce_valid_order_statuses_for_payment_complete answers nothing when the approved amount is lower
 *    than the total, or cannot be read: payment_complete() then sets no date, saves nothing and does not fire
 *    its completion action. Only this point marks the order as judged in this request, and only when the
 *    order's current status is in the incoming eligible list (an already Processing order is never judged).
 * 2. woocommerce_payment_complete_order_status answers "on-hold" in the same case. It only answers: it holds
 *    no state, so a manual Processing by an administrator is never reverted. It stops the paid date and the
 *    plugin's own release of a hold from marking the order paid.
 * 3. woocommerce_before_order_object_save puts the order back on hold when, later in the same request, the
 *    plugin asks for processing/completed anyway. Only orders judged at point 1 are touched.
 *
 * The approved amount per payment is what the plugin stored in "Mercado Pago - Payment <id>":
 * min(Amount, Paid + Coupon) - Refund. Interest paid on top of the price does not count; a lower paid
 * amount does. Approved payments are remembered by id, so two payments that add up to the total pass and
 * the same notification twice counts once. Other gateways are never touched.
 */
final class PaidAmountCheck
{
    public const GATEWAY_PREFIX = 'woo-mercado-pago-';
    public const LEDGER_META = '_bakata_mp_approved_amounts';
    public const NOTE_META = '_bakata_paid_check_note';
    private const PAYMENT_META = 'Mercado Pago - Payment ';
    private const IDS_META = '_Mercado_Pago_Payment_IDs';

    /** @var array<int, true> orders judged not paid enough during this request */
    private static array $held = [];

    public static function register(): void
    {
        add_filter('woocommerce_valid_order_statuses_for_payment_complete', [self::class, 'filterValid'], PHP_INT_MAX, 2);
        add_filter('woocommerce_payment_complete_order_status', [self::class, 'filterStatus'], PHP_INT_MAX, 3);
        add_action('woocommerce_before_order_object_save', [self::class, 'beforeSave'], PHP_INT_MAX, 1);
    }

    /** @param mixed $order */
    public static function filterValid($statuses, $order = null)
    {
        if (!self::isMercadoPagoOrder($order)) {
            return $statuses;
        }
        $id = (int) $order->get_id();
        $verdict = self::verdict($order);
        if ($verdict['ok']) {
            unset(self::$held[$id]);
            return $statuses;
        }
        // Only an order that WooCommerce would actually complete is judged: a repeat attempt on one already
        // Processing (or Completed) is refused by payment_complete() anyway, and arming the hold there would
        // put a paid order on hold at the gateway's next save and clear its paid date.
        if (!is_array($statuses) || !in_array($order->get_status(), $statuses, true)) {
            return $statuses;
        }
        self::$held[$id] = true;
        self::note($order, $verdict);
        return [];
    }

    /** @param mixed $order */
    public static function filterStatus($status, $orderId = 0, $order = null)
    {
        if (!self::isMercadoPagoOrder($order) || !in_array($status, wc_get_is_paid_statuses(), true)) {
            return $status;
        }
        // A shop manager's own status change is stock WooCommerce (paid date included), unless this request
        // is the gateway's notification (a manager's browser may open it) or already judged the order at point 1.
        $notification = isset($_GET['wc-api']) || isset($_POST['wc-api']) || str_contains((string) ($_SERVER['REQUEST_URI'] ?? ''), '/wc-api/');
        if (!$notification && !isset(self::$held[(int) $order->get_id()]) && is_user_logged_in() && current_user_can('manage_woocommerce')) {
            return $status;
        }
        return self::verdict($order)['ok'] ? $status : 'on-hold';
    }

    /** @param mixed $order */
    public static function beforeSave($order): void
    {
        if (!self::isMercadoPagoOrder($order)) {
            return;
        }
        self::dropUnearnedPaidDate($order);
        if (!isset(self::$held[(int) $order->get_id()])) {
            return;
        }
        if (in_array($order->get_status(), wc_get_is_paid_statuses(), true)) {
            $order->set_status('on-hold');
            // Never erase a paid date already saved: only the one this request set is dropped.
            $saved = $order->get_base_data()['date_paid'] ?? null;
            $order->set_date_paid(empty($saved) ? null : $saved);
        }
    }

    /**
     * The status filter answers "on-hold" for an underpaid order, and WC_Order::maybe_set_date_paid() sets the
     * paid date whenever the new status equals that answer: an ordinary move to on-hold would save a paid date.
     * Drop a date that is new in this save, never one that was already saved, and only for a non-paid status.
     *
     * @param mixed $order
     */
    private static function dropUnearnedPaidDate($order): void
    {
        if (in_array($order->get_status(), wc_get_is_paid_statuses(), true) || !$order->get_date_paid('edit')) {
            return;
        }
        $base = $order->get_base_data();
        if (!empty($base['date_paid']) || self::verdict($order)['ok']) {
            return;
        }
        $order->set_date_paid(null);
    }

    /**
     * @param mixed $order
     * @return array{ok: bool, paid: ?float, total: float, reason: string}
     */
    public static function verdict($order): array
    {
        $total = (float) $order->get_total();
        $unknown = ['ok' => false, 'paid' => null, 'total' => $total, 'reason' => 'unknown'];
        if (strtoupper((string) $order->get_currency()) !== 'COP') {
            return $unknown;
        }
        $ids = preg_split('/[^0-9]+/', (string) $order->get_meta(self::IDS_META, true), -1, PREG_SPLIT_NO_EMPTY);
        if (!$ids) {
            return $unknown;
        }
        $ledger = json_decode((string) $order->get_meta(self::LEDGER_META, true), true);
        $ledger = is_array($ledger) ? $ledger : [];
        $before = $ledger;
        foreach ($ids as $id) {
            $net = self::approvedAmount((string) $order->get_meta(self::PAYMENT_META . $id, true));
            if ($net === null) {
                return $unknown;
            }
            $ledger[$id] = $net;
        }
        if ($ledger !== $before) {
            $order->update_meta_data(self::LEDGER_META, (string) json_encode($ledger, JSON_FORCE_OBJECT));
        }
        $paid = array_sum(array_map('floatval', $ledger));
        return [
            'ok' => round($paid, 2) >= round($total, 2),
            'paid' => $paid,
            'total' => $total,
            'reason' => 'lower',
        ];
    }

    /** min(Amount, Paid + Coupon) - Refund from a stored "[Amount n]/[Paid n]/[Coupon n]/[Refund n]" line. */
    private static function approvedAmount(string $line): ?float
    {
        $found = [];
        foreach (['Amount', 'Paid', 'Coupon', 'Refund'] as $name) {
            if (preg_match('/\[' . $name . ' (\d+(?:\.\d+)?)\]/', $line, $m) === 1) {
                $found[$name] = (float) $m[1];
            }
        }
        if (!isset($found['Amount'], $found['Paid'])) {
            return null;
        }
        $net = min($found['Amount'], $found['Paid'] + ($found['Coupon'] ?? 0.0)) - ($found['Refund'] ?? 0.0);
        return max(0.0, $net);
    }

    /** @param mixed $order */
    private static function isMercadoPagoOrder($order): bool
    {
        return is_object($order) && method_exists($order, 'get_payment_method')
            && strncmp((string) $order->get_payment_method(), self::GATEWAY_PREFIX, strlen(self::GATEWAY_PREFIX)) === 0;
    }

    /** @param array{ok: bool, paid: ?float, total: float, reason: string} $verdict */
    private static function note($order, array $verdict): void
    {
        $key = md5($verdict['reason'] . '|' . var_export($verdict['paid'], true) . '|' . $verdict['total']);
        if ((string) $order->get_meta(self::NOTE_META, true) === $key) {
            return;
        }
        $money = static fn (float $v): string => '$' . number_format($v, 0, ',', '.') . ' COP';
        $text = $verdict['paid'] === null
            ? 'Mercado Pago aprobó el pago, pero no se pudo leer el monto aprobado. '
            : 'Mercado Pago aprobó ' . $money($verdict['paid']) . ', menos que el total del pedido (' . $money($verdict['total']) . '). ';
        $order->add_order_note($text . 'El pedido queda en espera: no se marcó como pagado. Revisar el pago en Mercado Pago antes de enviar.', 0);
        $order->update_meta_data(self::NOTE_META, $key);
    }
}
