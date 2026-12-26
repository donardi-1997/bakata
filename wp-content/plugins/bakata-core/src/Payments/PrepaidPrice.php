<?php
declare(strict_types=1);

namespace Bakata\Core\Payments;

/**
 * Two prices per product: the WooCommerce price is the cash-on-delivery price and an
 * optional prepaid price is lower. This class holds the pure rules (integers of COP, no
 * WordPress calls) so they run in scripts/test-prepaid-price.php without WordPress.
 * The browser never sends a price; the cart derives the saving from the payment method.
 */
final class PrepaidPrice
{
    public const META = '_bakata_prepaid_price';
    public const ORDER_PRICED_FOR = '_bakata_priced_for';
    public const LABEL = 'Ahorro por pago anticipado';
    public const FILTER = 'bakata_prepaid_gateway_prefixes';
    private const DEFAULT_PREFIXES = ['woo-mercado-pago-'];

    /** The one place that lists prepaid gateway ids (as prefixes); filterable. */
    public static function prefixes(): array
    {
        $prefixes = self::DEFAULT_PREFIXES;
        if (\function_exists('apply_filters')) {
            $prefixes = apply_filters(self::FILTER, $prefixes);
        }
        return \is_array($prefixes)
            ? array_values(array_filter($prefixes, static fn($p): bool => \is_string($p) && $p !== ''))
            : self::DEFAULT_PREFIXES;
    }

    public static function isPrepaidGateway(string $gatewayId, ?array $prefixes = null): bool
    {
        if ($gatewayId === '') {
            return false;
        }
        foreach ($prefixes ?? self::prefixes() as $prefix) {
            if (str_starts_with($gatewayId, $prefix)) {
                return true;
            }
        }
        return false;
    }

    /** Saving of one cart line: active price minus prepaid price, times quantity, never below zero. */
    public static function lineSaving(int $active, ?int $prepaid, int $quantity): int
    {
        if ($prepaid === null || $prepaid <= 0 || $quantity <= 0) {
            return 0;
        }
        return max(0, $active - $prepaid) * $quantity;
    }

    /**
     * @param list<array{active:int,prepaid:?int,qty:int}> $lines
     */
    public static function saving(array $lines, string $gatewayId, ?array $prefixes = null): int
    {
        if (!self::isPrepaidGateway($gatewayId, $prefixes)) {
            return 0;
        }
        $total = 0;
        foreach ($lines as $line) {
            $total += self::lineSaving((int) $line['active'], $line['prepaid'], (int) $line['qty']);
        }
        return $total;
    }

    /** @param list<array{active:int,prepaid:?int,qty:int}> $lines */
    public static function hasOffer(array $lines): bool
    {
        foreach ($lines as $line) {
            if (self::lineSaving($line['active'], $line['prepaid'], $line['qty']) > 0) {
                return true;
            }
        }
        return false;
    }

    /** Whole pesos from text such as "89900", "89.900" or "$ 89.900"; null when it is not a whole number. */
    public static function parse(string $raw): ?int
    {
        $text = trim(preg_replace('/^\s*\$\s*/', '', trim($raw)) ?? '');
        if (preg_match('/^\d+$/', $text) === 1 || preg_match('/^\d{1,3}(\.\d{3})+$/', $text) === 1) {
            return (int) str_replace('.', '', $text);
        }
        return null;
    }

    /**
     * @return array{status:string,price:?int,message:string} status is ok, clear or error
     */
    public static function validate(string $raw, int $activePrice): array
    {
        if (trim($raw) === '') {
            return ['status' => 'clear', 'price' => null, 'message' => ''];
        }
        $error = static fn(string $message): array => ['status' => 'error', 'price' => null, 'message' => $message];
        $price = self::parse($raw);
        if ($price === null) {
            return $error('El precio de pago anticipado debe ser un número entero de pesos, sin decimales.');
        }
        if ($price <= 0) {
            return $error('El precio de pago anticipado debe ser mayor que cero.');
        }
        if ($activePrice <= 0 || $price >= $activePrice) {
            return $error('El precio de pago anticipado debe ser menor que el precio actual (' . self::formatCop(max(0, $activePrice)) . ').');
        }
        return ['status' => 'ok', 'price' => $price, 'message' => ''];
    }

    /**
     * Gateways that match the price stored on an existing order. Older orders fall back to their saving line.
     *
     * @param list<string> $gatewayIds
     * @return list<string>
     */
    public static function gatewaysForOrder(bool $orderHasSaving, array $gatewayIds, ?array $prefixes = null, ?string $pricedFor = null): array
    {
        if ($pricedFor === 'prepaid' || ($pricedFor !== 'other' && $orderHasSaving)) {
            return array_values(array_filter($gatewayIds, static fn($id): bool => self::isPrepaidGateway((string) $id, $prefixes)));
        }
        if ($pricedFor === 'other') {
            return array_values(array_filter($gatewayIds, static fn($id): bool => !self::isPrepaidGateway((string) $id, $prefixes)));
        }
        return $gatewayIds;
    }

    /** @param list<array{name:string,total:mixed}> $fees Fee lines of an order. */
    public static function orderHasSaving(array $fees): bool
    {
        foreach ($fees as $fee) {
            if (($fee['name'] ?? '') === self::LABEL && is_numeric($fee['total'] ?? null) && (float) $fee['total'] < 0) {
                return true;
            }
        }
        return false;
    }

    /**
     * The method the checkout really uses: the session choice while it is available, otherwise the default
     * WooCommerce preselects when available, otherwise the first available one. Empty when none is.
     *
     * @param list<string> $availableIds
     */
    public static function methodUsed(string $session, array $availableIds, string $default): string
    {
        foreach ([$session, $default] as $candidate) {
            if ($candidate !== '' && \in_array($candidate, $availableIds, true)) {
                return $candidate;
            }
        }
        return (string) ($availableIds[0] ?? '');
    }

    /** @return array{prepaid:int,cod:int,saving:int}|null */
    public static function offer(int $active, ?int $prepaid): ?array
    {
        $saving = self::lineSaving($active, $prepaid, 1);
        return $saving > 0 ? ['prepaid' => (int) $prepaid, 'cod' => $active, 'saving' => $saving] : null;
    }

    public static function formatCop(int $amount): string
    {
        return '$ ' . number_format($amount, 0, ',', '.');
    }

    /** Whole pesos of a WooCommerce price string such as "99900" or "99900.00". */
    public static function pesos(mixed $price): int
    {
        return is_numeric($price) ? (int) round((float) $price) : 0;
    }

    /** Stored prepaid price of a product, or null when it has none or the value is not a whole peso amount. */
    public static function stored(mixed $value): ?int
    {
        $text = \is_scalar($value) ? (string) $value : '';
        return ctype_digit($text) && (int) $text > 0 ? (int) $text : null;
    }
}

/**
 * WooCommerce side: one negative fee line, "Ahorro por pago anticipado", decided by the server
 * from the payment method really used. Works for the block checkout (Store API) and, through
 * the session, the classic one.
 */
final class PrepaidPriceCart
{
    private static ?string $requestMethod = null;
    private static int $payOrderId = 0;
    private static bool $cartCheckout = false;

    public static function register(): void
    {
        add_filter('rest_request_before_callbacks', [self::class, 'captureRequest'], 10, 3);
        add_action('woocommerce_cart_calculate_fees', [self::class, 'addFee'], 20);
        add_action('woocommerce_store_api_checkout_order_processed', [self::class, 'reconcileOrder'], 5);
        add_filter('woocommerce_available_payment_gateways', [self::class, 'gatewaysForExistingOrder'], 100);
    }

    /** Both native pay-for-order flows reject gateways outside this list. */
    public static function gatewaysForExistingOrder($gateways)
    {
        if (!\is_array($gateways) || !$gateways) {
            return $gateways;
        }
        $orderId = self::$payOrderId;
        if ($orderId <= 0) {
            global $wp;
            $orderId = isset($wp->query_vars['order-pay']) ? absint($wp->query_vars['order-pay']) : (\function_exists('get_query_var') ? absint(get_query_var('order-pay')) : 0);
        }
        $order = $orderId > 0 ? wc_get_order($orderId) : null;
        if (!$order instanceof \WC_Order) {
            return $gateways;
        }
        $allowed = self::gatewaysMatchingOrder($order, array_map('strval', array_keys($gateways)));
        return array_intersect_key($gateways, array_flip($allowed));
    }

    private static function gatewaysMatchingOrder(\WC_Order $order, array $ids): array
    {
        $fees = [];
        foreach ($order->get_items('fee') as $item) {
            $fees[] = ['name' => $item->get_name(), 'total' => $item->get_total()];
        }
        return PrepaidPrice::gatewaysForOrder(PrepaidPrice::orderHasSaving($fees), $ids, null,
            (string) $order->get_meta(PrepaidPrice::ORDER_PRICED_FOR, true));
    }

    /** The checkout request names the method really used; it wins over whatever the session remembers. */
    public static function captureRequest($response, $handler, $request)
    {
        if (!$request instanceof \WP_REST_Request) {
            return $response;
        }
        $route = strtolower($request->get_route());
        self::$requestMethod = null;
        self::$payOrderId = 0;
        self::$cartCheckout = false;
        if (preg_match('#^/wc/store/v\d+/checkout/\d+/?$#', $route) === 1) {
            // Use the ID captured by the native route, not a query/body parameter.
            self::$payOrderId = absint($request->get_url_params()['id'] ?? 0);
            return $response;
        }
        self::$cartCheckout = preg_match('#^/wc/store/v\d+/checkout/?$#', $route) === 1;
        if (self::$cartCheckout
            && \in_array($request->get_method(), ['POST', 'PUT', 'PATCH'], true)) {
            $method = $request->get_param('payment_method');
            self::$requestMethod = \is_string($method) ? sanitize_text_field(wp_unslash($method)) : null;
        }
        return $response;
    }

    public static function chosenMethod(): string
    {
        if (self::$requestMethod !== null && self::$requestMethod !== '') {
            return self::$requestMethod;
        }
        // Classic checkout posts the method with the form.
        // phpcs:ignore WordPress.Security.NonceVerification.Missing
        if (($_SERVER['REQUEST_METHOD'] ?? '') === 'POST' && isset($_POST['payment_method']) && \is_string($_POST['payment_method'])
            && !(\defined('REST_REQUEST') && REST_REQUEST)) {
            // phpcs:ignore WordPress.Security.NonceVerification.Missing
            return sanitize_text_field(wp_unslash($_POST['payment_method']));
        }
        $session = \function_exists('WC') && WC()->session ? WC()->session->get('chosen_payment_method') : '';
        $session = \is_string($session) ? $session : '';
        if (!\function_exists('WC') || !WC()->payment_gateways()) {
            return $session;
        }
        // Same rule as the Checkout block: the session choice while its gateway is available (a gateway that is
        // enabled but not offered, for example cash on delivery for some shipping methods, does not count),
        // otherwise the default WooCommerce preselects, otherwise the first one offered. The first total is then right.
        $utils = '\\Automattic\\WooCommerce\\StoreApi\\Utilities\\PaymentUtils';
        $default = class_exists($utils) ? (string) $utils::get_default_payment_method() : '';
        return PrepaidPrice::methodUsed($session, array_map('strval', array_keys(WC()->payment_gateways()->get_available_payment_gateways())), $default);
    }

    /** @return list<array{active:int,prepaid:?int,qty:int}> */
    public static function lines(\WC_Cart $cart): array
    {
        $lines = [];
        foreach ($cart->get_cart() as $item) {
            $product = $item['data'] ?? null;
            if (!$product instanceof \WC_Product || !$product->is_type('simple')) {
                continue;
            }
            $lines[] = [
                'active' => PrepaidPrice::pesos($product->get_price()),
                'prepaid' => PrepaidPrice::stored($product->get_meta(PrepaidPrice::META, true)),
                'qty' => (int) ($item['quantity'] ?? 0),
            ];
        }
        return $lines;
    }

    public static function addFee(\WC_Cart $cart): void
    {
        $saving = PrepaidPrice::saving(self::lines($cart), self::chosenMethod());
        if ($saving <= 0) {
            return;
        }
        foreach ($cart->fees_api()->get_fees() as $fee) {
            if ($fee->name === PrepaidPrice::LABEL) {
                return; // never twice
            }
        }
        $cart->add_fee(PrepaidPrice::LABEL, -$saving, false);
    }

    /** Last check before payment: the stored line must match the method the order really uses. */
    public static function reconcileOrder(\WC_Order $order): void
    {
        $method = $order->get_payment_method();
        // Never reprice an existing order from a different cart. Check the native handler's order before payment.
        if (!self::$cartCheckout) {
            if ($method !== '' && self::gatewaysMatchingOrder($order, [$method]) === []) {
                throw new \Automattic\WooCommerce\StoreApi\Exceptions\RouteException(
                    'bakata_payment_method_price_mismatch', __('Ese medio de pago no corresponde al precio del pedido.', 'bakata-core'), 409
                );
            }
            return;
        }
        if (!\function_exists('WC') || !WC()->cart) {
            return;
        }
        $lines = self::lines(WC()->cart);
        $expected = PrepaidPrice::saving($lines, $method);
        $pricedFor = PrepaidPrice::hasOffer($lines) ? (PrepaidPrice::isPrepaidGateway($method) ? 'prepaid' : 'other') : '';
        $markerChanged = (string) $order->get_meta(PrepaidPrice::ORDER_PRICED_FOR, true) !== $pricedFor;
        if ($markerChanged) {
            if ($pricedFor === '') {
                $order->delete_meta_data(PrepaidPrice::ORDER_PRICED_FOR);
            } else {
                $order->update_meta_data(PrepaidPrice::ORDER_PRICED_FOR, $pricedFor);
            }
        }
        $current = 0;
        $stale = [];
        foreach ($order->get_items('fee') as $id => $item) {
            if ($item->get_name() === PrepaidPrice::LABEL) {
                $current += (int) round(-(float) $item->get_total());
                $stale[] = $id;
            }
        }
        if ($current === $expected) {
            if ($markerChanged) {
                $order->save();
            }
            return;
        }
        foreach ($stale as $id) {
            $order->remove_item($id);
        }
        if ($expected > 0) {
            $fee = new \WC_Order_Item_Fee();
            $fee->set_name(PrepaidPrice::LABEL);
            $fee->set_total(-$expected);
            $fee->set_tax_status('none');
            $order->add_item($fee);
        }
        $order->calculate_totals(false);
        $order->save();
    }

    /** First gateway of a kind that checkout really offers now, or null (an enabled gateway can still be unavailable). */
    public static function availableGatewayForKind(string $kind): ?string
    {
        foreach (array_keys(WC()->payment_gateways()->get_available_payment_gateways()) as $id) {
            if (($kind === 'cod' && $id === 'cod') || ($kind === 'prepaid' && PrepaidPrice::isPrepaidGateway((string) $id))) {
                return (string) $id;
            }
        }
        return null;
    }

    /** First enabled gateway id of a kind ("prepaid" or "cod"), or null. */
    public static function gatewayForKind(string $kind): ?string
    {
        foreach (WC()->payment_gateways()->payment_gateways() as $id => $gateway) {
            if ($gateway->enabled !== 'yes') {
                continue;
            }
            if (($kind === 'cod' && $id === 'cod') || ($kind === 'prepaid' && PrepaidPrice::isPrepaidGateway((string) $id))) {
                return (string) $id;
            }
        }
        return null;
    }
}
