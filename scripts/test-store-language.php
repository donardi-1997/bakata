<?php
declare(strict_types=1);
// Standalone: WordPress is stubbed, no network, no WooCommerce install.
// Run: php scripts/test-store-language.php
// Proves the Spanish (Colombia) WooCommerce bundle shipped inside Bakatá Core:
// the filters point WordPress at it only for the exact WooCommerce version it was built from,
// and the bundled files carry the customer-facing strings and never "contra reembolso".

$root = realpath(dirname(__DIR__) . '/wp-content/plugins/bakata-core');
$bundle = $root . '/languages/woocommerce/';
$manifestPath = $bundle . 'manifest.json';
$mode = $argv[1] ?? 'match';
$manifest = is_file($manifestPath) ? json_decode((string) file_get_contents($manifestPath), true) : null;
$bundled = is_array($manifest) ? (string) ($manifest['woocommerce_version'] ?? '') : '';

$langDir = '/var/www/html/wp-content/languages';
if ($mode === 'corepack') {
    // A real WordPress es_CO pack is installed: the bundled core strings must step aside.
    $langDir = sys_get_temp_dir() . '/bakata-core-pack-' . getmypid();
    @mkdir($langDir);
    file_put_contents($langDir . '/es_CO.mo', '');
    register_shutdown_function(static function () use ($langDir) { @unlink($langDir . '/es_CO.mo'); @rmdir($langDir); });
}
if ($mode === 'match' || $mode === 'corepack') {
    define('WC_VERSION', $bundled !== '' ? $bundled : '0');
} elseif ($mode === 'newer') {
    define('WC_VERSION', '99.0.0');
} elseif ($mode === 'absent') {
    // WooCommerce constants not defined at all.
} else {
    fwrite(STDERR, "unknown mode\n");
    exit(2);
}

define('ABSPATH', '/var/www/html/');
define('WP_LANG_DIR', $langDir);
$GLOBALS['filters'] = [];
function add_filter(string $hook, callable $callback, int $priority = 10, int $args = 1): bool
{
    $GLOBALS['filters'][$hook][] = [$callback, $args];
    return true;
}
function apply(string $hook, $value, ...$rest)
{
    foreach ($GLOBALS['filters'][$hook] ?? [] as [$callback, $args]) {
        $value = $callback($value, ...array_slice($rest, 0, $args - 1));
    }
    return $value;
}

$failures = [];
function check(bool $ok, string $label, string $detail = ''): void
{
    global $failures;
    echo ($ok ? 'ok   ' : 'FAIL ') . $label . ($ok || $detail === '' ? '' : ' :: ' . $detail) . "\n";
    if (!$ok) {
        $failures[] = $label;
    }
}

$classFile = $root . '/src/Language/WooCommerceTranslations.php';
check(is_file($classFile), 'language class exists');
check(is_array($manifest) && $bundled !== '', 'manifest names the WooCommerce version', $manifestPath);
if (!is_file($classFile) || $bundled === '') {
    echo "\n" . count($failures) . " failure(s)\n";
    exit(1);
}
require_once $classFile;
use Bakata\Core\Language\WooCommerceTranslations;

WooCommerceTranslations::register();
check(isset($GLOBALS['filters']['lang_dir_for_domain']), 'hooks lang_dir_for_domain');
check(isset($GLOBALS['filters']['load_textdomain_mofile']), 'hooks load_textdomain_mofile');
check(isset($GLOBALS['filters']['load_script_translation_file']), 'hooks load_script_translation_file');

$applies = in_array($mode, ['match', 'corepack'], true);
$blocksFrontend = md5('assets/client/blocks/checkout-frontend.js');
$wpDirPlugins = WP_LANG_DIR . '/plugins/';

// Textdomain directory (just-in-time loading, the path WooCommerce 11 uses).
$dir = apply('lang_dir_for_domain', false, 'woocommerce', 'es_CO');
check($dir === ($applies ? $bundle : false), 'woocommerce es_CO directory', var_export($dir, true));
$dir = apply('lang_dir_for_domain', $wpDirPlugins, 'woocommerce', 'es_CO');
check($dir === ($applies ? $bundle : $wpDirPlugins), 'an installed pack of the same version does not beat the bundle', var_export($dir, true));
check(apply('lang_dir_for_domain', false, 'woocommerce', 'es_ES') === false, 'other locales are untouched');
check(apply('lang_dir_for_domain', false, 'woocommerce', 'en_US') === false, 'English is untouched');
check(apply('lang_dir_for_domain', false, 'bakata-core', 'es_CO') === false, 'other text domains are untouched');
check(apply('lang_dir_for_domain', '/x/', 'default', 'es_CO') === '/x/', 'core text domain is untouched');

// Explicit load_textdomain() calls (WooCommerce custom path, WP-CLI).
$custom = WP_LANG_DIR . '/woocommerce/woocommerce-es_CO.mo';
$mo = apply('load_textdomain_mofile', $custom, 'woocommerce');
check($mo === ($applies ? $bundle . 'woocommerce-es_CO.mo' : $custom), 'mofile points to the bundle only when it applies', $mo);
check(apply('load_textdomain_mofile', $custom, 'other') === $custom, 'mofile of other domains is untouched');
$esEs = WP_LANG_DIR . '/plugins/woocommerce-es_ES.mo';
check(apply('load_textdomain_mofile', $esEs, 'woocommerce') === $esEs, 'mofile of other locales is untouched');
$php = apply('load_translation_file', WP_LANG_DIR . '/plugins/woocommerce-es_CO.l10n.php', 'woocommerce', 'es_CO');
check($php === ($applies ? $bundle . 'woocommerce-es_CO.l10n.php' : WP_LANG_DIR . '/plugins/woocommerce-es_CO.l10n.php'), 'l10n.php file points to the bundle only when it applies', $php);
check(apply('load_translation_file', WP_LANG_DIR . '/plugins/woocommerce-es_ES.l10n.php', 'woocommerce', 'es_ES') === WP_LANG_DIR . '/plugins/woocommerce-es_ES.l10n.php', 'l10n.php of other locales is untouched');

// Block (script) translations.
$json = $wpDirPlugins . 'woocommerce-es_CO-' . $blocksFrontend . '.json';
$mapped = apply('load_script_translation_file', $json, 'wc-checkout-block-frontend', 'woocommerce');
$expected = $bundle . 'woocommerce-es_CO-' . $blocksFrontend . '.json';
check($mapped === ($applies && is_file($expected) ? $expected : $json), 'checkout block JSON points to the bundle only when it applies', (string) $mapped);
$unknown = $wpDirPlugins . 'woocommerce-es_CO-' . str_repeat('0', 32) . '.json';
check(apply('load_script_translation_file', $unknown, 'x', 'woocommerce') === $unknown, 'a script that is not bundled keeps WordPress path');
check(apply('load_script_translation_file', $json, 'x', 'other') === $json, 'script translations of other domains are untouched');
check(apply('load_script_translation_file', false, 'x', 'woocommerce') === false, 'false stays false');
$pathTraversal = $wpDirPlugins . 'woocommerce-es_CO-../../manifest.json';
check(apply('load_script_translation_file', $pathTraversal, 'x', 'woocommerce') === $pathTraversal, 'only md5-named files are mapped');

// WordPress core strings the storefront shows (month and day names, skip link): bundled for es_CO
// only while no real WordPress pack is installed, whatever the WooCommerce version.
$core = $root . '/languages/wordpress/';
$coreInstalled = $mode === 'corepack';
$coreMo = apply('load_textdomain_mofile', WP_LANG_DIR . '/es_CO.mo', 'default');
check($coreMo === ($coreInstalled ? WP_LANG_DIR . '/es_CO.mo' : $core . 'es_CO.mo'), 'core es_CO mofile', (string) $coreMo);
$corePhp = apply('load_translation_file', WP_LANG_DIR . '/es_CO.l10n.php', 'default', 'es_CO');
check($corePhp === ($coreInstalled ? WP_LANG_DIR . '/es_CO.l10n.php' : $core . 'es_CO.l10n.php'), 'core es_CO l10n.php file', (string) $corePhp);
check(apply('load_textdomain_mofile', WP_LANG_DIR . '/es_ES.mo', 'default') === WP_LANG_DIR . '/es_ES.mo', 'core pack of other locales is untouched');
check(apply('load_textdomain_mofile', WP_LANG_DIR . '/admin-es_CO.mo', 'default') === WP_LANG_DIR . '/admin-es_CO.mo', 'admin pack is untouched');
check(apply('load_textdomain_mofile', WP_LANG_DIR . '/es_CO.mo', 'other') === WP_LANG_DIR . '/es_CO.mo', 'other domains keep their es_CO.mo');

if ($mode !== 'match') {
    echo "\n" . count($failures) . " failure(s)\n";
    exit($failures ? 1 : 0);
}

// The bundled data itself.
$messages = [];
$phpFile = $bundle . 'woocommerce-es_CO.l10n.php';
check(is_file($phpFile), 'l10n.php exists');
if (is_file($phpFile)) {
    $data = require $phpFile;
    $messages = $data['messages'] ?? [];
    check(($data['language'] ?? '') === 'es_CO', 'l10n.php language is es_CO');
}
$expectedStrings = [
    'Checkout' => 'Finalizar compra',
    'Place order' => 'Realizar el pedido',
    'View cart' => 'Ver carrito',
    'Cart' => 'Carrito',
    'Free!' => '¡GRATIS!',
    'Cash on delivery' => 'Pago contra entrega',
    'Order received' => 'Pedido recibido',
    'Thank you. Your order has been received.' => 'Gracias. Tu pedido ha sido recibido.',
    'Order details' => 'Detalles del pedido',
    'Payment method:' => 'Método de pago:',
    'Billing details' => 'Detalles de facturación',
    'Your order' => 'Tu pedido',
    'Cannot place an order, your cart is empty.' => 'No es posible realizar el pedido, tu carrito está vacío.',
    'Your review is awaiting moderation.' => 'Tu opinión está en espera de moderación.',
];
foreach ($expectedStrings as $english => $spanish) {
    $found = $messages[$english] ?? null;
    check($found === $spanish, 'php: ' . $english, var_export($found, true));
}
$added = $messages['%s has been added to your cart.'] ?? '';
$addedOne = explode("\0", (string) $added)[0];
check(str_contains($addedOne, 'carrito') && str_contains($addedOne, '%s'), 'php: added to cart notice is Spanish', $addedOne);

// MO and PHP must agree.
$moFile = $bundle . 'woocommerce-es_CO.mo';
check(is_file($moFile), 'mo exists');
if (is_file($moFile)) {
    $raw = (string) file_get_contents($moFile);
    $magic = unpack('V', substr($raw, 0, 4))[1];
    check($magic === 0x950412de, 'mo magic');
    $head = unpack('Vrev/Vn/Voo/Vto', substr($raw, 4, 16));
    $fromMo = [];
    for ($i = 0; $i < $head['n']; $i++) {
        $o = unpack('Vl/Vo', substr($raw, $head['oo'] + 8 * $i, 8));
        $t = unpack('Vl/Vo', substr($raw, $head['to'] + 8 * $i, 8));
        $key = substr($raw, $o['o'], $o['l']);
        $fromMo[explode("\0", $key)[0]] = substr($raw, $t['o'], $t['l']);
    }
    unset($fromMo['']);
    check(count($fromMo) === count($messages) && $messages !== [], 'mo and php carry the same number of messages', count($fromMo) . ' vs ' . count($messages));
    $diff = 0;
    foreach ($messages as $key => $value) {
        if (($fromMo[$key] ?? null) !== $value) {
            $diff++;
        }
    }
    check($diff === 0, 'mo and php carry the same translations', $diff . ' differ');
}

// Block JSON: every file is valid, the checkout strings are in Spanish.
$jsonStrings = [];
$jsonFiles = glob($bundle . 'woocommerce-es_CO-*.json') ?: [];
check(count($jsonFiles) > 0, 'block JSON files exist', (string) count($jsonFiles));
foreach ($jsonFiles as $file) {
    $decoded = json_decode((string) file_get_contents($file), true);
    if (!is_array($decoded) || !isset($decoded['locale_data']['messages'])) {
        check(false, 'valid block JSON ' . basename($file));
        continue;
    }
    foreach ($decoded['locale_data']['messages'] as $key => $value) {
        $jsonStrings[$key] = $value;
    }
}
$blockStrings = [
    'Contact information' => 'Información de contacto',
    'Free' => 'Gratis',
    'Please enter a valid %s' => 'Por favor, introduce un valor válido para %s',
    'Please select a valid option' => 'Por favor, selecciona una opción válida',
    'Place Order' => null,
    'Shipping address' => 'Dirección de envío',
    'Payment options' => null,
    'Order summary' => null,
    'Proceed to Checkout' => null,
];
foreach ($blockStrings as $english => $spanish) {
    $found = $jsonStrings[$english][0] ?? null;
    check(is_string($found) && $found !== '' && $found !== $english && ($spanish === null || $found === $spanish), 'json: ' . $english, var_export($found, true));
}

// The bundled core strings.
$coreMessages = [];
$corePhpFile = $core . 'es_CO.l10n.php';
check(is_file($corePhpFile) && is_file($core . 'es_CO.mo'), 'core l10n.php and mo exist');
if (is_file($corePhpFile)) {
    $coreMessages = (require $corePhpFile)['messages'] ?? [];
    $coreExpected = [
        'December' => 'diciembre',
        'Sunday' => 'domingo',
        "January abbreviation\4Jan" => 'ene',
        "genitive\4December" => 'diciembre',
        'Skip to content' => 'Saltar al contenido',
    ];
    foreach ($coreExpected as $key => $value) {
        check(($coreMessages[$key] ?? null) === $value, 'core: ' . str_replace("\4", ' / ', $key), var_export($coreMessages[$key] ?? null, true));
    }
}
$messages = array_merge($messages, $coreMessages);

// Never "contra reembolso"; neutral Colombian Spanish.
$bad = [];
$usted = '/\b(usted(es)?|ingrese|introduzca|escriba|haga clic|verifique|su carrito está|su método de pago|su pedido debido)\b/iu';
$rio = '/\b(pagás|tenés|tené|recibís|querés|podés|ingresá|hacé|seleccioná|elegí|acordate|vos|sos)\b/iu';
$vosotros = '/\b(vuestr[oa]s?|tenéis|podéis|queréis|introducid|seleccionad|haced|pulsad|comprobad|aseguraos|revisad|contactad|esperad|habéis|vais|estáis|sois)\b/iu';
$all = [];
foreach ($messages as $key => $value) {
    if (!str_contains((string) $key, 'search stopwords')) { // a word list, not sentences to the customer
        $all[] = $value;
    }
}
foreach ($jsonStrings as $value) {
    $all[] = is_array($value) ? implode("\0", $value) : $value;
}
foreach ($all as $value) {
    foreach (explode("\0", (string) $value) as $part) {
        if (preg_match('/contra[\s\x{00a0}]+reembolso/iu', $part)) {
            $bad['reembolso'][] = $part;
        }
        if (preg_match($rio, $part)) {
            $bad['rioplatense'][] = $part;
        }
        if (preg_match($usted, $part)) {
            $bad['usted'][] = $part;
        }
        if (preg_match($vosotros, $part)) {
            $bad['vosotros'][] = $part;
        }
    }
}
check(!isset($bad['reembolso']), 'no "contra reembolso" anywhere', json_encode(array_slice($bad['reembolso'] ?? [], 0, 3), JSON_UNESCAPED_UNICODE));
check(!isset($bad['rioplatense']), 'no Rioplatense forms', json_encode(array_slice($bad['rioplatense'] ?? [], 0, 3), JSON_UNESCAPED_UNICODE));
check(!isset($bad['usted']), 'no usted forms', json_encode(array_slice($bad['usted'] ?? [], 0, 3), JSON_UNESCAPED_UNICODE));
check(!isset($bad['vosotros']), 'no vosotros forms', json_encode(array_slice($bad['vosotros'] ?? [], 0, 3), JSON_UNESCAPED_UNICODE));

echo "\n" . count($failures) . " failure(s)\n";
if ($failures) {
    exit(1);
}
$self = escapeshellarg(PHP_BINARY) . ' ' . escapeshellarg(__FILE__);
foreach (['newer', 'absent', 'corepack'] as $other) {
    passthru($self . ' ' . $other, $code);
    if ($code !== 0) {
        exit($code);
    }
}
echo "store language: ok\n";
