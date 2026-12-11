<?php
/**
 * Opt-in catalog-only commercial transport. No Intelligence or scheduler hooks.
 */
declare(strict_types=1);

namespace Bakata\Core\Commerce;

final class CatalogProxy
{
    public static function register(): void
    {
        if (!defined('BAKATA_COMMERCE_PROXY_CONFIG')) {
            return;
        }
        add_filter('pre_http_request', [self::class, 'request'], PHP_INT_MAX, 3);
    }

    public static function allowed(string $url, string $method): bool
    {
        $parts = parse_url($url);
        if (!is_array($parts) || ($parts['scheme'] ?? '') !== 'https'
            || ($parts['host'] ?? '') !== 'api.dropi.co'
            || isset($parts['user']) || isset($parts['pass'])
            || isset($parts['query']) || isset($parts['fragment'])
            || (isset($parts['port']) && $parts['port'] !== 443)) {
            return false;
        }
        if ($method === 'GET' && preg_match('~\A/integrations/products/v2/[1-9][0-9]{0,11}\z~D', $parts['path'] ?? '')) {
            return true;
        }
        return in_array($method . ' ' . ($parts['path'] ?? ''), [
            'POST /integrations/products/index',
            'GET /integrations/categories/',
        ], true);
    }

    public static function request($preempt, array $args, string $url)
    {
        $host = parse_url($url, PHP_URL_HOST);
        if (!is_string($host) || strtolower($host) !== 'api.dropi.co') {
            return $preempt;
        }
        // Preserve denials from earlier guards; never replace them with live I/O.
        if ($preempt instanceof \WP_Error) {
            return $preempt;
        }
        // A preempted success must not bypass this adapter's policy either.
        $denied = static fn () => new \WP_Error('commerce_proxy_denied', 'Commercial request denied.');
        if ($preempt !== false) {
            return $denied();
        }
        $method = strtoupper((string) ($args['method'] ?? 'GET'));
        if (!self::allowed($url, $method) || !current_user_can('manage_woocommerce')
            || !function_exists('curl_init') || !defined('CURLPROXY_HTTPS')) {
            return $denied();
        }
        $file = constant('BAKATA_COMMERCE_PROXY_CONFIG');
        if (!is_string($file) || !is_readable($file)) {
            return $denied();
        }
        $config = json_decode((string) file_get_contents($file), true);
        if (!is_array($config)
            || ($config['proxy'] ?? '') !== 'https://bakata-commerce-proxy:8443'
            || !is_string($config['credential'] ?? null)
            || !str_starts_with($config['credential'], 'wordpress:')
            || !is_string($config['proxy_ca'] ?? null)
            || !is_readable($config['proxy_ca'])
            || !is_string($config['provider_ca'] ?? null)
            || !is_readable($config['provider_ca'])) {
            return $denied();
        }
        $headers = [];
        foreach (($args['headers'] ?? []) as $name => $value) {
            if (!is_string($name) || !is_scalar($value)
                || !in_array(strtolower($name), ['content-type', 'accept', 'dropi-integration-key'], true)
                || strpbrk($name . (string) $value, "\r\n") !== false) {
                return $denied();
            }
            $headers[] = $name . ': ' . (string) $value;
        }
        $body = $args['body'] ?? '';
        if (!is_string($body) || strlen($body) > 65536) {
            return $denied();
        }
        // Preserve WordPress HTTP API's actual caller identity and Requests transport.
        // Never fabricate a browser identity or forward cookies.
        $userAgent = $args['user-agent'] ?? ('WordPress/' . get_bloginfo('version') . '; ' . get_bloginfo('url'));
        if (!is_string($userAgent) || $userAgent === '' || strlen($userAgent) > 512
            || preg_match('/[\x00-\x1f\x7f]/', $userAgent)) {
            return $denied();
        }
        $responseBody = '';
        $responseHeaders = [];
        $headerBytes = 0;
        $handle = curl_init($url);
        if ($handle === false) {
            return $denied();
        }
        try {
            if (!curl_setopt_array($handle, [
                CURLOPT_PROXY => $config['proxy'],
                CURLOPT_PROXYTYPE => CURLPROXY_HTTPS,
                CURLOPT_PROXYAUTH => CURLAUTH_BASIC,
                CURLOPT_PROXYUSERPWD => $config['credential'],
                CURLOPT_NOPROXY => '',
                CURLOPT_PROXY_SSL_VERIFYPEER => true,
                CURLOPT_PROXY_SSL_VERIFYHOST => 2,
                CURLOPT_PROXY_CAINFO => $config['proxy_ca'],
                CURLOPT_SSL_VERIFYPEER => true,
                CURLOPT_SSL_VERIFYHOST => 2,
                CURLOPT_CAINFO => $config['provider_ca'],
                CURLOPT_PROTOCOLS => CURLPROTO_HTTPS,
                CURLOPT_REDIR_PROTOCOLS => CURLPROTO_HTTPS,
                CURLOPT_FOLLOWLOCATION => false,
                CURLOPT_MAXREDIRS => 0,
                CURLOPT_CONNECTTIMEOUT => 5,
                CURLOPT_TIMEOUT => 20,
                CURLOPT_CUSTOMREQUEST => $method,
                CURLOPT_HTTPHEADER => $headers,
                CURLOPT_USERAGENT => $userAgent,
                CURLOPT_HTTP_VERSION => CURL_HTTP_VERSION_1_1,
                CURLOPT_ENCODING => '',
                CURLOPT_SUPPRESS_CONNECT_HEADERS => true,
                CURLOPT_WRITEFUNCTION => static function ($curl, string $data) use (&$responseBody): int {
                    if (strlen($responseBody) + strlen($data) > 524288) {
                        return 0;
                    }
                    $responseBody .= $data;
                    return strlen($data);
                },
                CURLOPT_HEADERFUNCTION => static function ($curl, string $line) use (&$responseHeaders, &$headerBytes): int {
                    $headerBytes += strlen($line);
                    if ($headerBytes > 65536) {
                        return 0;
                    }
                    if (str_contains($line, ':')) {
                        [$name, $value] = explode(':', $line, 2);
                        $responseHeaders[strtolower(trim($name))] = trim($value);
                    }
                    return strlen($line);
                },
            ])) {
                return new \WP_Error('commerce_proxy_transport', 'Commercial TLS transport configuration failed.');
            }
            if ($method === 'POST' && !curl_setopt($handle, CURLOPT_POSTFIELDS, $body)) {
                return new \WP_Error('commerce_proxy_transport', 'Commercial TLS transport configuration failed.');
            }
            if (curl_exec($handle) === false) {
                return new \WP_Error('commerce_proxy_transport', 'Commercial TLS transport failed.');
            }
            $status = (int) curl_getinfo($handle, CURLINFO_RESPONSE_CODE);
            return [
                'headers' => $responseHeaders,
                'body' => $responseBody,
                'response' => ['code' => $status, 'message' => get_status_header_desc($status)],
                'cookies' => [],
                'filename' => null,
            ];
        } catch (\Throwable $error) {
            // Never expose credentials or raw transport errors in WordPress.
            return new \WP_Error('commerce_proxy_transport', 'Commercial TLS transport failed.');
        } finally {
            curl_close($handle);
        }
    }
}
