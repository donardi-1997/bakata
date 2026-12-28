<?php
declare(strict_types=1);

// Meta Pixel (browser only): which events exist, where they are sent from, and what never reaches Meta.
function add_action(string $hook, callable $callback, int $priority = 10, int $args = 1): void { $GLOBALS['mp_hooks'][$hook][] = $callback; }
function current_user_can(string $capability): bool { return $GLOBALS['mp_admin'] ?? false; }
function wp_unslash(mixed $value): mixed { return $value; }
function wp_json_encode(mixed $value, int $flags = 0): string|false { return json_encode($value, $flags); }
function esc_attr(string $value): string { return htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'); }
function esc_html(string $value): string { return htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'); }
function esc_js(string $value): string { return addslashes($value); }
function plugins_url(string $path, string $plugin): string { return 'https://shop.test/wp-content/plugins/bakata-core/' . $path; }
function get_option(string $key, mixed $default = false): mixed {
    return $key === 'bakata_analytics_settings' ? ($GLOBALS['mp_settings'] ?? $default) : $default;
}
foreach (['Consent', 'Providers', 'Store', 'Event', 'WooTracker', 'MetaPixel', 'Runtime'] as $file) {
    $path = __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/' . $file . '.php';
    if (!is_file($path)) throw new RuntimeException("Meta pixel: missing src/Analytics/$file.php");
    require_once $path;
}
use Bakata\Core\Analytics\MetaPixel;
use Bakata\Core\Analytics\Runtime;

function mp(bool $ok, string $label): void { if (!$ok) throw new RuntimeException('Meta pixel: ' . $label); }
function settings(string $pixel = '123456789012345', bool $enabled = true): void {
    $GLOBALS['mp_settings'] = ['enabled'=>$enabled,'ga4_measurement_id'=>'','gtm_container_id'=>'','clarity_project_id'=>'','meta_pixel_id'=>$pixel,'capi_enabled'=>false,'sync_enabled'=>false];
}
function visit(string $uri, ?array $consent, bool $admin = false): void {
    $_SERVER['REQUEST_URI'] = $uri; parse_str((string)parse_url($uri, PHP_URL_QUERY), $_GET);
    $_COOKIE = $consent === null ? [] : ['bakata_consent' => json_encode($consent)];
    $GLOBALS['mp_admin'] = $admin;
}
function events(string $html): array {
    mp(preg_match('#<script type="application/json" id="bakata-meta-events">(.*?)</script>#s', $html, $m) === 1, 'events block present');
    return json_decode($m[1], true, 512, JSON_THROW_ON_ERROR);
}
const ADS = ['analytics'=>false,'advertising'=>true,'clarity'=>false];
const KEY = 'wc_order_Zk39QxPLm2Vt7';
$base = ['path'=>'/', 'query'=>[], 'checkout'=>false, 'endpoint'=>false, 'order_received'=>false,
    'product'=>null, 'prices'=>[], 'cart'=>null, 'order'=>null, 'now'=>1800000000, 'salt'=>'test-salt'];
$cart = ['ids'=>['41'], 'value'=>99900, 'count'=>1, 'hash'=>'cafebabe'];
$order = ['id'=>7731, 'ids'=>['41'], 'value'=>109900, 'count'=>1, 'status'=>'processing', 'method'=>'cod', 'created'=>1799999000, 'sent'=>false];

// Page kinds: the pixel only ever runs in the page for open addresses.
mp(MetaPixel::kind($base) === 'open', 'home is open');
mp(MetaPixel::kind(['path'=>'/cart/'] + $base) === 'sensitive', 'cart is sensitive');
mp(MetaPixel::kind(['path'=>'/cart/', 'query'=>['cancel_order'=>'true','order_id'=>'7731']] + $base) === 'sensitive', 'failed payment return is sensitive');
mp(MetaPixel::kind(['path'=>'/shop/', 'query'=>['key'=>KEY]] + $base) === 'sensitive', 'order key in the query makes any page sensitive');
mp(MetaPixel::kind(['path'=>'/shop/', 'query'=>['utm_source'=>'facebook','fbclid'=>'abc']] + $base) === 'open', 'campaign parameters stay open');
foreach ([['orderby'=>'price','order'=>'desc'], ['paged'=>'2','product_cat'=>'drones','min_price'=>'1','max_price'=>'9','filter_color'=>'rojo','gclid'=>'x','ref'=>'fb','utm_campaign'=>'a']] as $q) mp(MetaPixel::kind(['path'=>'/shop/', 'query'=>$q] + $base) === 'open', 'allow-listed query: ' . json_encode($q));
foreach ([['s'=>'privacy-sentinel@example.invalid'], ['s'=>'x','post_type'=>'product'], ['status'=>'available'], ['order'=>'wc_order_x'], ['email'=>'a@b.co'], ['phone'=>'3105550142'], ['ref'=>'a@b.co'], ['unknown'=>'1']] as $q) mp(MetaPixel::kind(['path'=>'/', 'query'=>$q] + $base) === 'sensitive', 'not on the allow-list: ' . json_encode($q));
mp(!str_contains(MetaPixel::footer('123456789012345', ['query' => ['s' => 'privacy-sentinel@example.invalid']] + $base), 'connect.facebook.net'), 'search text never reaches the pixel');
mp(MetaPixel::kind(['path'=>'/my-account/orders/'] + $base) === 'sensitive', 'account is sensitive');
mp(MetaPixel::kind(['path'=>'/checkout/', 'checkout'=>true] + $base) === 'checkout', 'plain checkout');
mp(MetaPixel::kind(['path'=>'/checkout/', 'checkout'=>true, 'query'=>['x'=>'1']] + $base) === 'sensitive', 'checkout with a query is sensitive');
mp(MetaPixel::kind(['path'=>'/checkout/order-pay/7731/', 'checkout'=>true, 'endpoint'=>true, 'query'=>['pay_for_order'=>'true','key'=>KEY]] + $base) === 'sensitive', 'order-pay is sensitive');
mp(MetaPixel::kind(['path'=>'/checkout/order-received/7731/', 'checkout'=>true, 'endpoint'=>true, 'order_received'=>true, 'query'=>['key'=>KEY]] + $base) === 'order', 'order received');

// Open pages: base code, autoConfig off before init, PageView; ViewContent on the product.
$pid = '123456789012345';
$home = MetaPixel::footer($pid, $base);
mp(!str_contains($home, 'connect.facebook.net') && !str_contains($home, 'fbq(') && !str_contains($home, 'fbevents'), 'open page never loads fbevents in the storefront document');
mp(str_contains($home, 'sandbox="allow-scripts"') && !str_contains($home, 'allow-same-origin') && str_contains($home, 'src="/?bakata_meta_frame=1"'), 'open page uses the clean sandboxed frame');
$hev = events($home);
mp($hev['pixel'] === $pid && $hev['events'] === [['name'=>'PageView']], 'home hands only a PageView to the frame');
$product = MetaPixel::footer($pid, ['product'=>['id'=>41,'price'=>99900], 'path'=>'/product/dron/'] + $base);
$pev = events($product);
mp(array_column($pev['events'], 'name') === ['PageView', 'ViewContent'], 'PageView and ViewContent on the product page');
mp($pev['events'][1]['params'] === ['content_ids'=>['41'],'content_type'=>'product','value'=>99900,'currency'=>'COP'], 'ViewContent parameters, no num_items');
mp(!str_contains($product, 'connect.facebook.net') && str_contains($product, 'assets/js/meta-pixel.js') && str_contains($product, 'assets/js/meta-pixel-bridge.js'), 'bridge and AddToCart listener load, not the pixel');
mp(str_contains($product, '"41":99900'), 'price map for AddToCart');
// The only data that reaches the page's events block is the explicit shape: never the address, referrer or query.
$_SERVER['REQUEST_URI'] = '/shop/?utm_source=ana%40example.invalid#frag'; $_SERVER['HTTP_REFERER'] = 'https://x.invalid/?e=3105550142';
$noisy = MetaPixel::footer($pid, ['path'=>'/shop/', 'query'=>['utm_source'=>'3105550142-Calle-123','ref'=>'ana.perez'], 'product'=>['id'=>41,'price'=>99900]] + $base);
foreach (['3105550142', 'Calle-123', 'ana.perez', 'frag', 'x.invalid', 'utm_source'] as $needle) mp(!str_contains($noisy, $needle), "no raw address value in the page markup: $needle");
unset($_SERVER['HTTP_REFERER']);

// Checkout: no pixel in the page; InitiateCheckout goes through the clean sandboxed frame.
$co = MetaPixel::footer($pid, ['path'=>'/checkout/', 'checkout'=>true, 'cart'=>$cart] + $base);
mp(!str_contains($co, 'connect.facebook.net') && !str_contains($co, 'fbq('), 'checkout page does not load the pixel');
mp(!str_contains($co, 'PageView'), 'checkout sends no PageView');
mp(str_contains($co, 'sandbox="allow-scripts"') && !str_contains($co, 'allow-same-origin'), 'frame is sandboxed with an opaque origin');
mp(str_contains($co, 'referrerpolicy="no-referrer"') && str_contains($co, 'src="/?bakata_meta_frame=1"'), 'frame has a clean address and no referrer');
$ev = events($co);
mp(count($ev['events']) === 1 && $ev['events'][0]['name'] === 'InitiateCheckout', 'one InitiateCheckout');
mp($ev['events'][0]['params'] === ['content_ids'=>['41'],'content_type'=>'product','value'=>99900,'currency'=>'COP','num_items'=>1], 'InitiateCheckout parameters');
mp($ev['pixel'] === $pid, 'pixel id handed to the frame');
mp(preg_match('/\A[a-f0-9]{32}\z/', $ev['events'][0]['eventID']) === 1, 'InitiateCheckout eventID');
mp(MetaPixel::footer($pid, ['path'=>'/checkout/', 'checkout'=>true, 'cart'=>null] + $base) === '', 'empty cart: nothing');

// Order received: Purchase through the frame, and not one detail of the order in the HTML.
$orderPage = ['path'=>'/checkout/order-received/7731/', 'checkout'=>true, 'endpoint'=>true, 'order_received'=>true, 'query'=>['key'=>KEY, 'payment_id'=>'998877']];
$html = MetaPixel::footer($pid, ['order'=>$order] + $orderPage + $base);
mp(!str_contains($html, 'connect.facebook.net') && !str_contains($html, 'fbq('), 'order page does not load the pixel');
$ev = events($html);
mp(count($ev['events']) === 1 && $ev['events'][0]['name'] === 'Purchase', 'one Purchase');
mp($ev['events'][0]['params'] === ['content_ids'=>['41'],'content_type'=>'product','value'=>109900,'currency'=>'COP','num_items'=>1], 'Purchase parameters');
mp(preg_match('/\A[a-f0-9]{32}\z/', $ev['events'][0]['eventID']) === 1, 'Purchase eventID');
foreach ([KEY, 'order-received', '7731', '998877', 'payment_id', 'key=', 'ack'] as $secret) mp(!str_contains($html, $secret), "order page HTML never contains $secret");
mp(!method_exists(MetaPixel::class, 'ackOrder') && !method_exists(MetaPixel::class, 'serveAck'), 'no acknowledgement endpoint or token');
foreach (['pending','failed','cancelled','refunded'] as $status) mp(MetaPixel::footer($pid, ['order'=>['status'=>$status, 'method'=>'woo-mercado-pago-basic'] + $order] + $orderPage + $base) === '', "no Purchase while $status");
mp(MetaPixel::footer($pid, ['order'=>['status'=>'processing', 'method'=>'woo-mercado-pago-basic'] + $order] + $orderPage + $base) !== '', 'paid Mercado Pago order sends');
mp(MetaPixel::footer($pid, ['order'=>['status'=>'on-hold', 'method'=>'cod'] + $order] + $orderPage + $base) !== '', 'COD on hold sends');
mp(MetaPixel::footer($pid, ['order'=>['status'=>'on-hold', 'method'=>'bacs'] + $order] + $orderPage + $base) === '', 'bank transfer on hold does not send');
mp(MetaPixel::footer($pid, ['order'=>['created'=>1800000000 - 90000] + $order] + $orderPage + $base) === '', 'old order does not send');
mp(MetaPixel::footer($pid, ['order'=>null] + $orderPage + $base) === '', 'unverified order key: nothing');
mp(MetaPixel::footer($pid, ['path'=>'/cart/', 'query'=>['cancel_order'=>'true','order_id'=>'7731','_wpnonce'=>'abcdef1234'], 'cart'=>$cart, 'order'=>$order] + $base) === '', 'failed payment return to the cart: nothing at all');

// Frame page: static, no order data, pixel only after a message from its parent.
$frame = MetaPixel::frameHtml();
mp(str_contains($frame, 'name="referrer" content="no-referrer"') && str_contains($frame, 'noindex'), 'frame meta');
mp(str_contains($frame, 'assets/js/meta-pixel-frame.js') && !str_contains($frame, 'connect.facebook.net'), 'frame loads only its own script');
mp(!str_contains($frame, $pid), 'frame page carries no pixel id');
$resp = MetaPixel::frameResponse(['bakata_meta_frame'=>'1'], '/', true);
mp($resp['status'] === 200 && $resp['headers']['Cache-Control'] === 'no-store' && $resp['body'] === $frame, 'frame served when configured');
mp(str_contains($resp['headers']['Content-Security-Policy'] ?? '', "frame-ancestors 'self'") && ($resp['headers']['X-Frame-Options'] ?? '') === 'SAMEORIGIN', 'frame cannot be embedded by foreign pages');
mp(MetaPixel::frameResponse(['bakata_meta_frame'=>'1'], '/', false)['status'] === 404, 'frame closed with no pixel id');
mp(MetaPixel::frameResponse(['bakata_meta_frame'=>'1', 'key'=>'x'], '/', true) === null, 'frame ignores other queries');
mp(MetaPixel::frameResponse(['other'=>'1'], '/', true) === null, 'frame needs its own query');
mp(MetaPixel::frameResponse(['bakata_meta_frame'=>'1'], '/shop/', true) === null, 'frame only at the front page');

// Head: referrer policy on sensitive pages when a pixel is configured (even before consent).
mp(str_contains(MetaPixel::head($pid, ['path'=>'/cart/'] + $base), 'name="referrer" content="strict-origin"'), 'sensitive page cuts the referrer');
mp(MetaPixel::head($pid, $base) === '', 'open page keeps the referrer policy');
mp(MetaPixel::head('', ['path'=>'/cart/'] + $base) === '', 'no pixel id: no head output');

// Wiring through Runtime::render(): consent, admin, config.
settings(); visit('/shop/', ADS);
ob_start(); Runtime::render(); $shop = (string)ob_get_clean();
mp(str_contains($shop, '"name":"PageView"') && !str_contains($shop, 'connect.facebook.net'), 'Runtime hands PageView to the frame with advertising consent');
visit('/shop/', null);
ob_start(); Runtime::render(); $none = (string)ob_get_clean();
mp(!str_contains($none, 'fbevents') && !str_contains($none, 'bakata-meta') && !str_contains($none, 'meta-pixel'), 'no consent: no pixel code');
visit('/shop/', ['analytics'=>true,'advertising'=>false,'clarity'=>true]);
ob_start(); Runtime::render(); $other = (string)ob_get_clean();
mp(!str_contains($other, 'fbevents') && !str_contains($other, 'bakata-meta'), 'other purposes do not enable Meta');
visit('/shop/', ADS, true);
ob_start(); Runtime::render(); $admin = (string)ob_get_clean();
mp(!str_contains($admin, 'fbevents') && !str_contains($admin, 'bakata-meta'), 'administrators excluded');
settings(''); visit('/shop/', ADS);
ob_start(); Runtime::render(); $empty = (string)ob_get_clean();
mp(!str_contains($empty, 'fbevents') && !str_contains($empty, 'bakata-meta') && !str_contains($empty, 'iframe') && !str_contains($empty, 'meta-pixel'), 'empty pixel id: nothing loaded');
mp(MetaPixel::head('', ['path'=>'/cart/'] + $base) === '' && Runtime::metaPixelId() === '', 'empty pixel id: no id for head or frame');
settings('123456789012345', false); visit('/shop/', ADS);
ob_start(); Runtime::render(); $off = (string)ob_get_clean();
mp(!str_contains($off, 'bakata-meta'), 'analytics disabled: nothing loaded');
settings(); visit('/shop/?key=' . KEY, ADS);
ob_start(); Runtime::render(); $keyed = (string)ob_get_clean();
mp(!str_contains($keyed, 'bakata-meta') && !str_contains($keyed, KEY), 'order key in the address of an open page: nothing');
// GA4, GTM and Clarity keep the path-only gate: a search with ?order=asc or ?status=available still renders them.
$all = ['analytics'=>true,'advertising'=>true,'clarity'=>true];
$thirdParties = static function (string $metaId): void { settings($metaId); $GLOBALS['mp_settings']['ga4_measurement_id'] = 'G-TEST'; $GLOBALS['mp_settings']['gtm_container_id'] = 'GTM-TEST'; $GLOBALS['mp_settings']['clarity_project_id'] = 'clarity-test'; };
foreach (['123456789012345', ''] as $metaId) foreach (['/shop/?order=asc', '/shop/?status=available'] as $uri) {
    $thirdParties($metaId);
    visit($uri, $all);
    ob_start(); Runtime::render(); $third = (string)ob_get_clean();
    mp(str_contains($third, 'googletagmanager.com/gtag/js') && str_contains($third, 'gtm.js') && str_contains($third, 'clarity.ms/tag/'), "GA4, GTM and Clarity render on $uri (meta '$metaId')");
    mp(str_contains($third, 'bakata-meta-events') === ($metaId !== '' && $uri === '/shop/?order=asc'), "Meta only where the address is on its allow-list: $uri");
}
$thirdParties('123456789012345'); visit('/shop/', $all);
ob_start(); Runtime::render(); $plain = (string)ob_get_clean();
mp(str_contains($plain, 'googletagmanager.com/gtag/js') && str_contains($plain, '"name":"PageView"'), 'open address: all providers');
visit('/cart/?order=asc', $all);
ob_start(); Runtime::render(); $cart = (string)ob_get_clean();
mp(!str_contains($cart, 'googletagmanager.com') && !str_contains($cart, 'clarity.ms') && !str_contains($cart, 'bakata-meta'), 'cart path: no provider');
echo "Meta pixel: OK\n";
