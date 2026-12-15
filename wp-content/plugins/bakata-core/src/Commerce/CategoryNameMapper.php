<?php
/**
 * Pure Dropify category id -> name mapping for the products request payload.
 *
 * No WordPress, vendor or network calls live here: the caller injects a
 * category-provider callable returning a map of category id => category
 * name (or null when unavailable). The mapper only rewrites numeric
 * category elements it can resolve; everything else is returned
 * byte-unchanged so an unresolved filter stays visible (the provider
 * returns zero rows for an id) instead of silently becoming unfiltered.
 */
declare(strict_types=1);

namespace Bakata\Core\Commerce;

final class CategoryNameMapper
{
    /** @var \Closure(): mixed */
    private \Closure $provider;

    /**
     * @param callable(): mixed $provider Returns an id => name map, or
     *                                    null/anything invalid when the
     *                                    categories list is unavailable.
     */
    public function __construct(callable $provider)
    {
        $this->provider = \Closure::fromCallable($provider);
    }

    /**
     * Rewrite numeric elements of $data['category'] using the provider map.
     * $context mirrors the producer filter argument and is accepted for
     * signature compatibility; $data itself is the source of truth, so a
     * missing 'category' key is a no-op even if the context carries a raw
     * value. All other keys are preserved untouched and in order.
     */
    public function apply(array $data, mixed $context = null): array
    {
        if (!\array_key_exists('category', $data) || !\is_array($data['category'])) {
            return $data;
        }
        if (!self::needsMapping($data['category'])) {
            return $data;
        }
        try {
            $map = self::normalizeMap(($this->provider)());
        } catch (\Throwable) {
            return $data;
        }
        if ($map === null) {
            return $data;
        }
        return self::applyMap($data, $map);
    }

    /**
     * Pure core: replace each numeric element that exists in $map with its
     * name; keep names, empty strings and unmapped ids exactly as-is.
     * Returns $data unchanged when nothing resolves.
     *
     * @param array<string, string>|null $map Normalized id => name map.
     */
    public static function applyMap(array $data, ?array $map): array
    {
        if ($map === null || $map === []
            || !\array_key_exists('category', $data)
            || !\is_array($data['category'])) {
            return $data;
        }
        $changed = false;
        $categories = [];
        foreach ($data['category'] as $key => $element) {
            $id = self::numericId($element);
            if ($id !== null && isset($map[$id])) {
                $element = $map[$id];
                $changed = true;
            }
            $categories[$key] = $element;
        }
        if (!$changed) {
            return $data;
        }
        $result = $data;
        $result['category'] = $categories;
        return $result;
    }

    /**
     * Validate a provider-supplied map. Keys must be non-negative integer
     * ids (int or digit string; leading zeros are normalized away) and
     * values non-empty name strings. Invalid entries are dropped; a map
     * with no valid entry (or a non-array input) yields null.
     *
     * @return array<string, string>|null
     */
    public static function normalizeMap(mixed $map): ?array
    {
        if (!\is_array($map) || $map === []) {
            return null;
        }
        $normalized = [];
        foreach ($map as $key => $name) {
            $id = self::numericId($key);
            if ($id === null || !\is_string($name)) {
                continue;
            }
            $name = \trim($name);
            if ($name === '' || isset($normalized[$id])) {
                continue;
            }
            $normalized[$id] = $name;
        }
        return $normalized === [] ? null : $normalized;
    }

    /** True when at least one element is a numeric category id. */
    private static function needsMapping(array $categories): bool
    {
        foreach ($categories as $element) {
            if (self::numericId($element) !== null) {
                return true;
            }
        }
        return false;
    }

    /**
     * Normalized id string for an int or digit-string element, else null.
     * Names, empty strings, floats and signed/decimal strings are not ids.
     */
    private static function numericId(mixed $value): ?string
    {
        if (\is_int($value)) {
            return $value >= 0 ? (string) $value : null;
        }
        if (!\is_string($value)) {
            return null;
        }
        $digits = \trim($value);
        if ($digits === '' || !\ctype_digit($digits)) {
            return null;
        }
        $digits = \ltrim($digits, '0');
        return $digits === '' ? '0' : $digits;
    }
}
