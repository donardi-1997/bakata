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

    public static function register(): void
    {
        add_filter('rest_request_before_callbacks', [self::class, 'captureRequest'], 10, 3);
        add_action('woocommerce_cart_calculate_fees', [self::class, 'addFee'], 20);
        add_action('woocommerce_store_api_checkout_order_processed', [self::class, 'reconcileOrder'], 5);
    }

    /** The checkout request names the method really used; it wins over whatever the session remembers. */
    public static function captureRequest($response, $handler, $request)
    {
        if (!$request instanceof \WP_REST_Request) {
            return $response;
        }
        $route = $request->get_route();
        if (!str_starts_with($route, '/wc/store/')) {
            return $response;
        }
        self::$requestMethod = null;
        if (preg_match('#^/wc/store/v\d+/checkout/?$#', $route) === 1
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
        $utils = '\\Automattic\\WooCommerce\\StoreApi\\Utilities\\PaymentUtils';
        if (!class_exists($utils) || !\function_exists('WC') || !WC()->payment_gateways()) {
            return $session;
        }
        // Same rule as the Checkout block: the session choice while its gateway is enabled,
        // otherwise the default method WooCommerce preselects, so the first total is already right.
        $enabled = $utils::get_enabled_payment_gateways();
        return $session !== '' && isset($enabled[$session]) ? $session : (string) $utils::get_default_payment_method();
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
        if (!\function_exists('WC') || !WC()->cart) {
            return;
        }
        $expected = PrepaidPrice::saving(self::lines(WC()->cart), $order->get_payment_method());
        $current = 0;
        $stale = [];
        foreach ($order->get_items('fee') as $id => $item) {
            if ($item->get_name() === PrepaidPrice::LABEL) {
                $current += (int) round(-(float) $item->get_total());
                $stale[] = $id;
            }
        }
        if ($current === $expected) {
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
