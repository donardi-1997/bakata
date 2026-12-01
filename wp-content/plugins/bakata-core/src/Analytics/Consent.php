<?php
declare(strict_types=1);

namespace Bakata\Core\Analytics;

/** Purpose-specific consent. Unknown and denied are intentionally equivalent for transport. */
final class ConsentManager
{
    public const ANALYTICS = 'analytics';
    public const ADVERTISING = 'advertising';
    public const CLARITY = 'clarity';
    public const PURPOSES = [self::ANALYTICS, self::ADVERTISING, self::CLARITY];

    public static function defaults(): array
    {
        return array_fill_keys(self::PURPOSES, false);
    }

    public static function normalize(mixed $value): array
    {
        $result = self::defaults();
        if (!is_array($value)) return $result;
        foreach (self::PURPOSES as $purpose) {
            $result[$purpose] = ($value[$purpose] ?? false) === true;
        }
        return $result;
    }

    public static function allows(array $consent, string $purpose): bool
    {
        return in_array($purpose, self::PURPOSES, true) && self::normalize($consent)[$purpose];
    }

    public static function revoke(array $consent, ?array $purposes = null): array
    {
        $result = self::normalize($consent);
        foreach ($purposes ?? self::PURPOSES as $purpose) {
            if (isset($result[$purpose])) $result[$purpose] = false;
        }
        return $result;
    }

    public static function excluded(bool $isAdmin, bool $isTest, bool $configured = false): bool
    {
        return $isAdmin || $isTest || !$configured;
    }
}

/** No PII, URLs, query strings or raw search terms enter the external event layer. */
final class AnalyticsSanitizer
{
    public static function pageType(string $path): string
    {
        $path = strtolower(trim(parse_url($path, PHP_URL_PATH) ?: '', '/'));
        if ($path === '') return 'home';
        foreach (['checkout' => 'checkout', 'cart' => 'cart', 'account' => 'other', 'my-account' => 'other'] as $needle => $type) {
            if (str_contains($path, $needle)) return $type;
        }
        return 'other';
    }

    public static function utm(mixed $value): ?string
    {
        if (!is_string($value)) return null;
        $value = strtolower(trim($value));
        $value = preg_replace('/[^a-z0-9._-]+/', '-', $value) ?? '';
        $value = trim(substr($value, 0, 80), '-');
        return $value === '' ? null : $value;
    }

    public static function channel(?string $source, ?string $medium): string
    {
        $source = self::utm($source); $medium = self::utm($medium);
        if ($medium === 'cpc' || $medium === 'ppc') return 'paid_search';
        if ($medium === 'social' || in_array($source, ['facebook', 'instagram', 'tiktok'], true)) return 'paid_social';
        if ($medium === 'email') return 'email';
        if ($source === 'whatsapp') return 'whatsapp';
        return $source === null ? 'direct' : ($medium ?? 'referral');
    }
}
