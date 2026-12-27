<?php
declare(strict_types=1);

namespace Bakata\Core\Analytics;

/**
 * Meta Pixel, browser side only.
 *
 * fbevents sends document.location (and document.referrer) by itself, and the order page address carries the order
 * key. So the pixel never runs in the cart, checkout or order pages. InitiateCheckout and Purchase are handed, as plain
 * data, to a hidden sandboxed iframe whose address is the clean "/?bakata_meta_frame=1": its origin is opaque, so it
 * cannot read the page around it, it has no referrer, and it is the only place fbevents runs for those two events.
 */
final class MetaPixel
{
    public const FRAME_QUERY = 'bakata_meta_frame';
    private const FRESH_SECONDS = 86400;
    private const SENT_META = '_bakata_meta_purchase_sent';
    private const SENSITIVE_PATHS = ['/checkout', '/cart', '/my-account', '/account', 'order-received', 'payment'];
    private const SENSITIVE_QUERY = ['key', 'order', 'order_id', 'order-pay', 'order-received', 'pay_for_order', 'cancel_order',
        '_wpnonce', 'payment_id', 'collection_id', 'collection_status', 'status', 'external_reference', 'payment_type',
        'merchant_order_id', 'preference_id', 'site_id', 'processing_mode', 'merchant_account_id', 'email', 'billing_email'];
    private const JSON_FLAGS = JSON_HEX_TAG | JSON_HEX_AMP | JSON_HEX_APOS | JSON_HEX_QUOT | JSON_UNESCAPED_SLASHES;

    public static function register(): void
    {
        add_action('wp_head', [self::class, 'printHead'], 1);
        add_action('template_redirect', [self::class, 'serveFrame'], 0);
    }

    // ---- decisions (pure) -------------------------------------------------------------------------------------

    /** open | checkout | order | sensitive */
    public static function kind(array $ctx): string
    {
        $path = strtolower((string)($ctx['path'] ?? ''));
        $query = array_map('strtolower', array_map('strval', array_keys((array)($ctx['query'] ?? []))));
        if (!empty($ctx['order_received']) || str_contains($path, 'order-received')) return 'order';
        if (!empty($ctx['checkout']) && empty($ctx['endpoint']) && $query === []) return 'checkout';
        foreach (self::SENSITIVE_PATHS as $needle) if (str_contains($path, $needle)) return 'sensitive';
        return array_intersect($query, self::SENSITIVE_QUERY) !== [] ? 'sensitive' : 'open';
    }

    public static function purchaseEligible(array $order, int $now): bool
    {
        if (!empty($order['sent'])) return false;
        $status = (string)($order['status'] ?? ''); $method = (string)($order['method'] ?? '');
        $paid = in_array($status, ['processing', 'completed'], true) || ($status === 'on-hold' && $method === 'cod');
        $created = (int)($order['created'] ?? 0);
        return $paid && $created > 0 && $now - $created <= self::FRESH_SECONDS && ($order['ids'] ?? []) !== [];
    }

    public static function purchaseEventId(int $orderId, string $salt): string
    {
        return substr(hash_hmac('sha256', 'meta-purchase|' . $orderId, $salt), 0, 32);
    }

    private static function checkoutEventId(string $cartHash, string $salt): string
    {
        return substr(hash_hmac('sha256', 'meta-checkout|' . $cartHash, $salt), 0, 32);
    }

    private static function content(array $ids, int $value, ?int $count): array
    {
        $params = ['content_ids' => array_values(array_map('strval', $ids)), 'content_type' => 'product', 'value' => $value, 'currency' => 'COP'];
        if ($count !== null) $params['num_items'] = $count;
        return $params;
    }

    /** Events for the frame (checkout and order pages): list of name, params, eventID. */
    private static function frameEvents(string $kind, array $ctx): array
    {
        $salt = (string)($ctx['salt'] ?? '');
        if ($kind === 'checkout' && is_array($ctx['cart'] ?? null) && ($ctx['cart']['ids'] ?? []) !== []) {
            $cart = $ctx['cart'];
            return [['name' => 'InitiateCheckout', 'params' => self::content($cart['ids'], (int)$cart['value'], (int)$cart['count']),
                'eventID' => self::checkoutEventId((string)$cart['hash'], $salt)]];
        }
        if ($kind === 'order' && is_array($ctx['order'] ?? null) && self::purchaseEligible($ctx['order'], (int)($ctx['now'] ?? time()))) {
            $order = $ctx['order'];
            return [['name' => 'Purchase', 'params' => self::content($order['ids'], (int)$order['value'], (int)$order['count']),
                'eventID' => self::purchaseEventId((int)$order['id'], $salt)]];
        }
        return [];
    }

    // ---- markup -----------------------------------------------------------------------------------------------

    private static function id(string $pixel): string { return preg_match('/\A[A-Za-z0-9_-]{1,80}\z/', $pixel) === 1 ? $pixel : ''; }

    private static function asset(string $file): string
    {
        $path = dirname(__DIR__, 2) . '/assets/js/' . $file;
        $url = function_exists('plugins_url') ? plugins_url('assets/js/' . $file, dirname(__DIR__, 2) . '/bakata-core.php') : '/wp-content/plugins/bakata-core/assets/js/' . $file;
        return $url . '?ver=' . (is_file($path) ? (string)filemtime($path) : '1');
    }

    /** What goes in the footer once consent, configuration and exclusions have allowed the pixel. */
    public static function footer(string $pixel, array $ctx): string
    {
        $pixel = self::id($pixel);
        if ($pixel === '') return '';
        $kind = self::kind($ctx);
        if ($kind === 'checkout' || $kind === 'order') {
            $events = self::frameEvents($kind, $ctx);
            if ($events === []) return '';
            $json = (string)json_encode(['pixel' => $pixel, 'events' => $events], self::JSON_FLAGS);
            return '<script type="application/json" id="bakata-meta-events">' . $json . '</script>'
                . '<script src="' . esc_attr(self::asset('meta-pixel-bridge.js')) . '"></script>'
                . '<iframe id="bakata-meta-frame" src="/?' . self::FRAME_QUERY . '=1" sandbox="allow-scripts" referrerpolicy="no-referrer" title="" tabindex="-1" aria-hidden="true" hidden style="display:none"></iframe>';
        }
        if ($kind !== 'open') return '';
        $events = [];
        if (is_array($ctx['product'] ?? null)) {
            $events[] = ['name' => 'ViewContent', 'params' => self::content([(int)$ctx['product']['id']], (int)$ctx['product']['price'], null)];
        }
        $prices = [];
        foreach ((array)($ctx['prices'] ?? []) as $id => $price) $prices[(string)(int)$id] = (int)$price;
        if (is_array($ctx['product'] ?? null)) $prices[(string)(int)$ctx['product']['id']] = (int)$ctx['product']['price'];
        $esc = esc_js($pixel);
        $js = 'try{var r=document.referrer;if(r){var u=new URL(r);if(u.origin===location.origin&&(u.pathname+u.search)!=="/"){Object.defineProperty(document,"referrer",{configurable:true,get:function(){return u.origin+"/"}})}}}catch(e){}'
            . '!function(f,b,e,v,n,t,s){if(f.fbq)return;n=f.fbq=function(){n.callMethod?n.callMethod.apply(n,arguments):n.queue.push(arguments)};if(!f._fbq)f._fbq=n;n.push=n;n.loaded=!0;n.version="2.0";n.queue=[];t=b.createElement(e);t.async=!0;t.src=v;t.dataset.bakataProvider="meta";s=b.getElementsByTagName(e)[0];s.parentNode.insertBefore(t,s)}(window,document,"script","https://connect.facebook.net/en_US/fbevents.js");'
            . 'fbq("set","autoConfig",false,"' . $esc . '");fbq("init","' . $esc . '");fbq("track","PageView");';
        if ($events !== []) $js .= '(' . json_encode($events, self::JSON_FLAGS) . ').forEach(function(e){fbq("track",e.name,e.params)});';
        return '<script>' . $js . 'window.bakataMetaPixel={prices:' . ($prices === [] ? '{}' : json_encode($prices, self::JSON_FLAGS)) . '};</script>'
            . '<script async src="' . esc_attr(self::asset('meta-pixel.js')) . '"></script>';
    }

    /** Sensitive pages never hand their address to the next page, whether or not the visitor has accepted yet. */
    public static function head(string $pixel, array $ctx): string
    {
        if (self::id($pixel) === '' || self::kind($ctx) === 'open') return '';
        return '<meta name="referrer" content="strict-origin">';
    }

    public static function frameHtml(): string
    {
        return '<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="referrer" content="no-referrer"><meta name="robots" content="noindex,nofollow"><title></title></head><body>'
            . '<script src="' . esc_attr(self::asset('meta-pixel-frame.js')) . '"></script></body></html>';
    }

    /** null: not a request for the frame. */
    public static function frameResponse(array $query, string $path, bool $configured): ?array
    {
        if ($query !== [self::FRAME_QUERY => '1'] || $path !== '/') return null;
        if (!$configured) return ['status' => 404, 'headers' => ['Cache-Control' => 'no-store'], 'body' => ''];
        return ['status' => 200, 'headers' => ['Content-Type' => 'text/html; charset=utf-8', 'Cache-Control' => 'no-store',
            'Referrer-Policy' => 'no-referrer', 'X-Robots-Tag' => 'noindex, nofollow'], 'body' => self::frameHtml()];
    }

    // ---- WordPress glue -----------------------------------------------------------------------------------------

    public static function printHead(): void
    {
        echo self::head(Runtime::metaPixelConfigured(), self::context(false));
    }

    public static function serveFrame(): void
    {
        $path = (string)parse_url((string)($_SERVER['REQUEST_URI'] ?? ''), PHP_URL_PATH);
        $response = self::frameResponse(is_array($_GET) ? $_GET : [], $path, Runtime::metaPixelConfigured() !== '');
        if ($response === null) return;
        if (function_exists('status_header')) status_header($response['status']);
        foreach ($response['headers'] as $name => $value) header($name . ': ' . $value);
        echo $response['body'];
        exit;
    }

    /** Called by Runtime::render() only after consent, configuration and exclusions allowed the pixel. */
    public static function render(string $pixel): void
    {
        $ctx = self::context(true);
        $html = self::footer($pixel, $ctx);
        if ($html === '') return;
        if (self::kind($ctx) === 'order' && is_array($ctx['order'] ?? null)) self::markPurchaseSent((int)$ctx['order']['id']);
        echo $html;
    }

    private static function markPurchaseSent(int $orderId): void
    {
        $order = function_exists('wc_get_order') ? wc_get_order($orderId) : null;
        if (!$order) return;
        $order->update_meta_data(self::SENT_META, (string)time());
        $order->save_meta_data();
    }

    private static function price(mixed $product): int
    {
        return is_object($product) && method_exists($product, 'get_price') ? (int)round((float)$product->get_price()) : 0;
    }

    /** Request facts the decisions above need. Nothing from here is printed except product, cart and order ids and totals. */
    public static function context(bool $withData): array
    {
        $uri = (string)($_SERVER['REQUEST_URI'] ?? '');
        $ctx = ['path' => (string)parse_url($uri, PHP_URL_PATH), 'query' => is_array($_GET) ? $_GET : [],
            'checkout' => function_exists('is_checkout') && is_checkout(),
            'endpoint' => function_exists('is_wc_endpoint_url') && is_wc_endpoint_url(),
            'order_received' => function_exists('is_order_received_page') && is_order_received_page(),
            'product' => null, 'prices' => [], 'cart' => null, 'order' => null, 'now' => time(),
            'salt' => function_exists('wp_salt') ? wp_salt('auth') : 'bakata'];
        if (!$withData) return $ctx;
        $kind = self::kind($ctx);
        if ($kind === 'open' && function_exists('wc_get_product')) {
            if (function_exists('is_product') && is_product() && function_exists('get_queried_object_id')) {
                $price = self::price(wc_get_product(get_queried_object_id()));
                if ($price > 0) $ctx['product'] = ['id' => (int)get_queried_object_id(), 'price' => $price];
            }
            $posts = isset($GLOBALS['wp_query']->posts) && is_array($GLOBALS['wp_query']->posts) ? array_slice($GLOBALS['wp_query']->posts, 0, 60) : [];
            foreach ($posts as $post) {
                if (!is_object($post) || ($post->post_type ?? '') !== 'product') continue;
                $price = self::price(wc_get_product((int)$post->ID));
                if ($price > 0) $ctx['prices'][(int)$post->ID] = $price;
            }
        }
        if ($kind === 'checkout' && function_exists('WC') && WC()->cart && !WC()->cart->is_empty()) {
            $cart = WC()->cart; $ids = [];
            foreach ($cart->get_cart() as $line) $ids[(int)$line['product_id']] = true;
            $ctx['cart'] = ['ids' => array_map('strval', array_keys($ids)),
                'value' => (int)round((float)$cart->get_cart_contents_total() + (float)$cart->get_cart_contents_tax()),
                'count' => (int)$cart->get_cart_contents_count(), 'hash' => (string)$cart->get_cart_hash() . '|' . (WC()->session ? (string)WC()->session->get_customer_id() : '')];
        }
        if ($kind === 'order' && function_exists('wc_get_order') && function_exists('get_query_var')) {
            $order = wc_get_order((int)get_query_var('order-received'));
            $key = isset($_GET['key']) && is_string($_GET['key']) ? wp_unslash($_GET['key']) : '';
            if ($order && $key !== '' && hash_equals((string)$order->get_order_key(), $key)) {
                $ids = []; $count = 0;
                foreach ($order->get_items() as $item) { $ids[(int)$item->get_product_id()] = true; $count += (int)$item->get_quantity(); }
                $created = $order->get_date_created();
                $ctx['order'] = ['id' => (int)$order->get_id(), 'ids' => array_map('strval', array_keys($ids)), 'value' => (int)round((float)$order->get_total()),
                    'count' => $count, 'status' => (string)$order->get_status(), 'method' => (string)$order->get_payment_method(),
                    'created' => $created ? (int)$created->getTimestamp() : 0, 'sent' => (string)$order->get_meta(self::SENT_META) !== ''];
            }
        }
        return $ctx;
    }
}
