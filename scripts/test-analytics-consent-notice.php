<?php
declare(strict_types=1);

// Consent notice: the markup Runtime::render() prints, what it links to, and what it enqueues.
// The cookie, purposes and data attributes are shared with other code and tests, so they are pinned here too.
function add_action(string $hook, callable $callback, int $priority = 10, int $args = 1): void { $GLOBALS['cn_hooks'][$hook][] = $callback; }
function current_user_can(string $capability): bool { return $GLOBALS['cn_admin'] ?? false; }
function wp_unslash(mixed $value): mixed { return $value; }
function wp_json_encode(mixed $value, int $flags = 0): string|false { return json_encode($value, $flags); }
function esc_attr(string $value): string { return htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'); }
function esc_html(string $value): string { return htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'); }
function esc_url(string $value): string { return htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'); }
function esc_js(string $value): string { return addslashes($value); }
function plugins_url(string $path, string $plugin): string { return 'https://shop.test/wp-content/plugins/bakata-core/' . $path; }
function get_privacy_policy_url(): string { return $GLOBALS['cn_privacy'] ?? ''; }
function wp_enqueue_style(string $handle, string $src = '', array $deps = [], $ver = false, $media = 'all'): void { $GLOBALS['cn_enqueued'][] = ['style', $handle, $src]; }
function wp_enqueue_script(string $handle, string $src = '', array $deps = [], $ver = false, $args = []): void { $GLOBALS['cn_enqueued'][] = ['script', $handle, $src, $args]; }
function wp_register_script(string $handle, $src, array $deps = [], $ver = false, $args = []): void { $GLOBALS['cn_registered'][$handle] = [$src, $args]; }
function wp_add_inline_script(string $handle, string $data): void { $GLOBALS['cn_inline'][$handle] = $data; }
function get_option(string $key, mixed $default = false): mixed { return $key === 'bakata_analytics_settings' ? ($GLOBALS['cn_settings'] ?? $default) : $default; }
foreach (['Consent', 'Providers', 'Store', 'Event', 'WooTracker', 'Runtime'] as $file) {
    require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/' . $file . '.php';
}
use Bakata\Core\Analytics\Runtime;

function cn(bool $ok, string $label): void { if (!$ok) throw new RuntimeException('Consent notice: ' . $label); }
function page(?array $consent, bool $admin = false, string $uri = '/shop/'): string {
    $_SERVER['REQUEST_URI'] = $uri; $_GET = [];
    $_COOKIE = $consent === null ? [] : ['bakata_consent' => json_encode($consent)];
    $GLOBALS['cn_admin'] = $admin;
    ob_start(); Runtime::render(); return (string)ob_get_clean();
}
$GLOBALS['cn_settings'] = ['enabled'=>true,'ga4_measurement_id'=>'G-TEST123','gtm_container_id'=>'','clarity_project_id'=>'','meta_pixel_id'=>'','capi_enabled'=>false,'sync_enabled'=>false];
$GLOBALS['cn_privacy'] = 'https://shop.test/politica-de-privacidad/';

$first = page(null);
// The exact copy approved by the owner.
foreach (['¿Nos ayudas a mejorar Bakatá?',
    '<p class="bakata-consent__text">Somos una tienda colombiana que está empezando. Si aceptas, podemos medir cómo se usa la tienda para saber qué te sirve y qué mejorar. Si prefieres que no, la tienda funciona igual.</p>',
    '>Sí, acepto<', '>No, gracias<', '>Elegir qué compartir<', '>Cómo cuidamos tus datos<'] as $text) {
    cn(str_contains($first, $text), 'copy: ' . $text);
}
cn(!str_contains($first, 'Aceptar opcionales') && !str_contains($first, 'Configurar preferencias') && !str_contains($first, 'Usamos analítica opcional') && !str_contains($first, 'nuestros anuncios con servicios como Meta'), 'old copy is gone');
// Privacy link comes from the WordPress function, not a fixed address.
cn(str_contains($first, '<a class="bakata-consent__link" href="https://shop.test/politica-de-privacidad/">Cómo cuidamos tus datos</a>'), 'privacy link from get_privacy_policy_url');
$GLOBALS['cn_privacy'] = 'https://other.test/privacidad/';
cn(str_contains(page(null), 'href="https://other.test/privacidad/"') && !str_contains(page(null), 'politica-de-privacidad'), 'privacy link follows the configured page');
$GLOBALS['cn_privacy'] = '';
cn(!str_contains(page(null), 'Cómo cuidamos tus datos') && !str_contains(page(null), '<a '), 'no privacy page: no dead link');
$GLOBALS['cn_privacy'] = 'https://shop.test/politica-de-privacidad/';

// Labelled region, not an unlabelled dialog; hidden until the script shows it (nothing broken without JavaScript).
cn(preg_match('#<section id="bakata-consent"[^>]*aria-labelledby="bakata-consent-title"#', $first) === 1, 'labelled region');
cn(preg_match('#id="bakata-consent-title"#', $first) === 1, 'title id exists');
cn(!str_contains($first, 'role="dialog"'), 'not a dialog that traps nothing');
cn(preg_match('#<section id="bakata-consent"[^>]*\shidden[\s>]#', $first) === 1, 'hidden until the script opens it');
cn(preg_match('#<section id="bakata-consent"[^>]*data-bakata-first#', $first) === 1, 'first visit is marked');
cn(!str_contains($first, 'bakata-consent-open'), 'no footer link before a choice');

// Shared contract: data-config, data-bakata-consent values, choice attributes, nothing preselected.
cn(preg_match('#data-config="\{&quot;ga4&quot;:&quot;G-TEST123&quot;,&quot;gtm&quot;:&quot;&quot;,&quot;clarity&quot;:&quot;&quot;,&quot;meta&quot;:&quot;&quot;\}"#', $first) === 1, 'data-config unchanged');
foreach (['all', 'none', 'configure', 'save'] as $action) cn(substr_count($first, 'data-bakata-consent="' . $action . '"') === 1, 'action ' . $action);
foreach (['analytics', 'advertising', 'clarity'] as $purpose) cn(preg_match('#<input type="checkbox" data-bakata-choice="' . $purpose . '">#', $first) === 1, 'unchecked ' . $purpose);
// Accept and reject: identical class, same container, accessible names that say what they do and start with the visible text.
preg_match('#<button ([^>]*)data-bakata-consent="all"([^>]*)>#', $first, $all); preg_match('#<button ([^>]*)data-bakata-consent="none"([^>]*)>#', $first, $none);
cn(str_contains($all[0], 'class="bakata-consent__button"') && str_contains($none[0], 'class="bakata-consent__button"'), 'accept and reject share one class');
cn(!str_contains($all[0], 'style=') && !str_contains($none[0], 'style='), 'no inline style on the choices');
cn(preg_match('#aria-label="(Sí, acepto[^"]+)"#', $all[0], $a) === 1 && preg_match('#aria-label="(No, gracias[^"]+)"#', $none[0], $n) === 1 && $a[1] !== $n[1], 'accessible names are clear and different');
cn(preg_match('#<div class="bakata-consent__actions">\s*<button[^>]*data-bakata-consent="all"[^>]*>[^<]*</button><button[^>]*data-bakata-consent="none"[^>]*>[^<]*</button></div>#', $first) === 1, 'accept and reject are siblings on one level');
cn(preg_match('#<button[^>]*class="bakata-consent__quiet"[^>]*data-bakata-consent="configure"[^>]*aria-expanded="false"#', $first) === 1 || preg_match('#<button[^>]*data-bakata-consent="configure"[^>]*class="bakata-consent__quiet"#', $first) === 1, 'configure is the quieter option');
cn(!str_contains($first, 'style="'), 'no inline style anywhere in the notice');
cn(!str_contains($first, 'document.cookie'), 'cookie logic lives in the script file');

// After a choice: the footer link, the notice stays hidden, checkboxes show the saved choice.
$chosen = page(['analytics'=>true,'advertising'=>false,'clarity'=>false]);
cn(preg_match('#<button type="button" id="bakata-consent-open" class="bakata-consent-preferences" hidden>Preferencias de privacidad</button>#', $chosen) === 1, 'footer link after a choice');
cn(!str_contains($chosen, 'data-bakata-first'), 'not first visit');
cn(str_contains($chosen, 'data-bakata-choice="analytics" checked') && !str_contains($chosen, 'data-bakata-choice="advertising" checked'), 'saved choice is shown');

// Assets: a stylesheet and an inline script from the plugin (no second request), nothing for administrators.
$GLOBALS['cn_enqueued'] = []; $GLOBALS['cn_admin'] = false; $_COOKIE = []; $_SERVER['REQUEST_URI'] = '/shop/';
Runtime::assets();
$styles = array_values(array_filter($GLOBALS['cn_enqueued'], fn($e) => $e[0] === 'style')); $scripts = array_values(array_filter($GLOBALS['cn_enqueued'], fn($e) => $e[0] === 'script'));
cn(count($styles) === 1 && str_contains($styles[0][2], 'assets/css/consent-notice.css'), 'stylesheet enqueued');
cn(count($scripts) === 1 && $GLOBALS['cn_registered'][$scripts[0][1]] === [false, ['in_footer' => true]], 'footer script without a source URL');
cn($GLOBALS['cn_inline'][$scripts[0][1]] === file_get_contents(__DIR__ . '/../wp-content/plugins/bakata-core/assets/js/consent-notice.js'), 'inline payload is the plugin script');
$GLOBALS['cn_enqueued'] = []; $GLOBALS['cn_admin'] = true; Runtime::assets();
cn($GLOBALS['cn_enqueued'] === [], 'administrators get no notice assets');
cn(page(null, true) === '', 'administrators get no notice');
echo "Consent notice: OK\n";
