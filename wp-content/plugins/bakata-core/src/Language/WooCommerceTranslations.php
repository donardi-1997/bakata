<?php
/**
 * Spanish (Colombia) for WooCommerce, shipped inside the release.
 *
 * The production server has no internet and cannot install language packs, so the translation
 * files travel with Bakatá Core: the PHP strings (.l10n.php / .mo) and the block (JavaScript)
 * strings (.json). They are used only for the WooCommerce version they were built from
 * (languages/woocommerce/manifest.json); on any other version WordPress and WooCommerce keep
 * their own translation. Nothing is written to disk or to the database.
 *
 * The few WordPress core strings that the storefront and the emails show (month and day names,
 * the skip link) travel in languages/wordpress/. They load only while no real es_CO WordPress pack
 * is installed in WP_LANG_DIR.
 */

declare(strict_types=1);

namespace Bakata\Core\Language;

defined('ABSPATH') || exit;

final class WooCommerceTranslations
{
    private const DOMAIN = 'woocommerce';
    private const LOCALE = 'es_CO';
    private const CORE_DOMAIN = 'default';

    /** @var array<string,mixed>|null */
    private static ?array $manifest = null;

    public static function register(): void
    {
        // JIT loading (WordPress 6.6+): where WordPress looks for woocommerce-es_CO.mo / .l10n.php.
        add_filter('lang_dir_for_domain', [self::class, 'directory'], 10, 3);
        // Explicit load_textdomain() calls.
        add_filter('load_textdomain_mofile', [self::class, 'moFile'], 10, 2);
        add_filter('load_translation_file', [self::class, 'translationFile'], 10, 3);
        // Cart, checkout and the other WooCommerce blocks.
        add_filter('load_script_translation_file', [self::class, 'scriptFile'], 10, 3);
    }

    public static function directory(mixed $path, mixed $domain = '', mixed $locale = ''): mixed
    {
        return self::applies((string) $domain, (string) $locale) ? self::dir() : $path;
    }

    public static function moFile(mixed $file, mixed $domain = ''): mixed
    {
        if (!is_string($file)) {
            return $file;
        }
        if ((string) $domain === self::CORE_DOMAIN && basename($file) === self::LOCALE . '.mo') {
            return self::coreApplies() ? self::coreDir() . basename($file) : $file;
        }
        if (basename($file) !== self::DOMAIN . '-' . self::LOCALE . '.mo') {
            return $file;
        }
        return self::applies((string) $domain, self::LOCALE) ? self::dir() . basename($file) : $file;
    }

    public static function translationFile(mixed $file, mixed $domain = '', mixed $locale = ''): mixed
    {
        if (is_string($file) && (string) $domain === self::CORE_DOMAIN && (string) $locale === self::LOCALE
            && in_array(basename($file), [self::LOCALE . '.mo', self::LOCALE . '.l10n.php'], true)) {
            return self::coreApplies() ? self::coreDir() . basename($file) : $file;
        }
        if (!is_string($file) || !in_array(basename($file), [
            self::DOMAIN . '-' . self::LOCALE . '.mo',
            self::DOMAIN . '-' . self::LOCALE . '.l10n.php',
        ], true)) {
            return $file;
        }
        return self::applies((string) $domain, (string) $locale) ? self::dir() . basename($file) : $file;
    }

    public static function scriptFile(mixed $file, mixed $handle = '', mixed $domain = ''): mixed
    {
        if (!is_string($file) || !self::applies((string) $domain, self::LOCALE)
            || !preg_match('/^' . self::DOMAIN . '-' . self::LOCALE . '-([0-9a-f]{32})\.json$/', basename($file), $match)) {
            return $file;
        }
        $bundled = self::dir() . basename($file);
        return is_file($bundled) ? $bundled : $file;
    }

    private static function applies(string $domain, string $locale): bool
    {
        if ($domain !== self::DOMAIN || $locale !== self::LOCALE || !defined('WC_VERSION')) {
            return false;
        }
        $manifest = self::manifest();
        return is_string($manifest['woocommerce_version'] ?? null)
            && $manifest['woocommerce_version'] !== ''
            && $manifest['woocommerce_version'] === WC_VERSION;
    }

    private static function coreApplies(): bool
    {
        if (!defined('WP_LANG_DIR')) {
            return false;
        }
        $installed = rtrim((string) WP_LANG_DIR, '/\\') . '/' . self::LOCALE;
        return !is_readable($installed . '.mo') && !is_readable($installed . '.l10n.php')
            && is_readable(self::coreDir() . self::LOCALE . '.mo');
    }

    private static function coreDir(): string
    {
        return dirname(__DIR__, 2) . '/languages/wordpress/';
    }

    private static function dir(): string
    {
        return dirname(__DIR__, 2) . '/languages/woocommerce/';
    }

    /** @return array<string,mixed> */
    private static function manifest(): array
    {
        if (self::$manifest === null) {
            $raw = is_readable(self::dir() . 'manifest.json') ? file_get_contents(self::dir() . 'manifest.json') : false;
            $decoded = is_string($raw) ? json_decode($raw, true) : null;
            self::$manifest = is_array($decoded) ? $decoded : [];
        }
        return self::$manifest;
    }
}
