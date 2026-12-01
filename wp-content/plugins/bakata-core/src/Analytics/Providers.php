<?php
declare(strict_types=1);

namespace Bakata\Core\Analytics;

final class AnalyticsConfig
{
    public const OPTION = 'bakata_analytics_settings';
    public static function defaults(): array { return ['enabled' => false, 'ga4_measurement_id' => '', 'gtm_container_id' => '', 'clarity_project_id' => '', 'meta_pixel_id' => '', 'capi_enabled' => false, 'sync_enabled' => false]; }
    public static function get(): array
    {
        $raw = function_exists('get_option') ? get_option(self::OPTION, []) : [];
        $value = array_merge(self::defaults(), is_array($raw) ? $raw : []);
        foreach (['ga4_measurement_id','gtm_container_id','clarity_project_id','meta_pixel_id'] as $key) $value[$key] = preg_replace('/[^A-Za-z0-9_-]/', '', (string)$value[$key]) ?? '';
        return $value;
    }
    public static function active(string $provider): bool { $c = self::get(); return $c['enabled'] && $c[$provider] !== ''; }
}

final class ProviderGate
{
    public static function allowed(string $provider, array $consent, bool $excluded): bool
    {
        if ($excluded) return false;
        $purpose = $provider === 'clarity_project_id' ? ConsentManager::CLARITY : ($provider === 'meta_pixel_id' ? ConsentManager::ADVERTISING : ConsentManager::ANALYTICS);
        return ConsentManager::allows($consent, $purpose) && AnalyticsConfig::active($provider);
    }
}

interface AnalyticsHttpClient { public function get(string $url, array $headers = []): array; }

final class SyncJob
{
    private array $cache = [];
    public function __construct(private AnalyticsHttpClient $http) {}
    /** Official endpoint adapter primitive: disabled unless explicitly configured, bounded and paginated. */
    public function run(string $provider, string $endpoint, array $params = [], int $maxPages = 10): array
    {
        if (!AnalyticsConfig::get()['sync_enabled']) return ['status' => 'disabled', 'items' => [], 'pages' => 0];
        if (!in_array($provider, ['ga4','search_console','meta','clarity'], true) || !preg_match('#\Ahttps://#i', $endpoint)) return ['status' => 'rejected', 'items' => [], 'pages' => 0];
        $items = []; $pages = 0; $next = null;
        do {
            $query = $params; if ($next !== null) $query['page_token'] = $next;
            $url = $endpoint . (str_contains($endpoint, '?') ? '&' : '?') . http_build_query($query);
            $cacheKey = hash('sha256', $provider.'|'.$url);
            $response = $this->cache[$cacheKey] ?? null;
            if ($response === null) {
                for ($attempt = 0; $attempt < 3; ++$attempt) {
                    $response = $this->http->get($url);
                    if (($response['status'] ?? 500) >= 200 && ($response['status'] ?? 500) < 300) break;
                }
                if (($response['status'] ?? 500) >= 200 && ($response['status'] ?? 500) < 300) $this->cache[$cacheKey] = $response;
            }
            ++$pages;
            if (($response['status'] ?? 500) < 200 || ($response['status'] ?? 500) >= 300) return ['status'=>'retryable_error','items'=>$items,'pages'=>$pages];
            $body = is_array($response['body'] ?? null) ? $response['body'] : [];
            $batch = is_array($body['items'] ?? null) ? $body['items'] : [];
            $items = array_merge($items, array_slice($batch, 0, 1000));
            $next = is_string($body['next_page_token'] ?? null) ? $body['next_page_token'] : null;
        } while ($next !== null && $pages < $maxPages);
        return ['status' => $next === null ? 'fresh' : 'bounded', 'items' => $items, 'pages' => $pages];
    }
}
