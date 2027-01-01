<?php
/**
 * Opt-in commercial transport for reviewed provider reads. No Intelligence or
 * scheduler hooks.
 */
declare(strict_types=1);

namespace Bakata\Core\Commerce;

final class CatalogProxy
{
    private const PROXY = 'https://bakata-commerce-proxy:8443';
    private const PROXY_CREDENTIAL_PREFIX = 'wordpress:';
    private const MAX_REQUEST_BODY = 65536;
    // Outgoing WhatsApp files: 16 MiB plus the multipart envelope, on the
    // upload route only, with more time to send it.
    private const MAX_UPLOAD_REQUEST_BODY = 16777216 + 65536;
    private const MAX_RESPONSE_BODY = 524288;
    // Only the Dropi catalog index read may return a multi-megabyte page.
    // A measured page at offset 6070 was 17803879 decompressed bytes; every
    // other reviewed endpoint keeps the 512 KiB cap above.
    private const MAX_PRODUCTS_INDEX_RESPONSE_BODY = 33554432;
    private const PRODUCTS_INDEX_PATH = '/integrations/products/index';
    // Incoming WhatsApp files live on this exact host. Only it gets the file
    // size cap and the longer timeout.
    private const MEDIA_HOST = 'lookaside.fbsbx.com';
    private const MAX_MEDIA_RESPONSE_BODY = 16777216;
    private const TIMEOUT = 20;
    private const MEDIA_TIMEOUT = 30;
    private const UPLOAD_TIMEOUT = 60;
    private const MAX_RESPONSE_HEADERS = 65536;
    private const MAX_HEADER_VALUE = 8192;
    private const MAX_CA_BYTES = 1048576;
    private const DROPI_HEADERS = ['accept', 'content-type', 'dropi-integration-key'];
    // The plugin's request context adds its platform, product and integrator ids
    // and a JSON content type for the preference creation.
    private const MERCADO_PAGO_HEADERS = ['accept', 'authorization', 'content-type',
        'x-platform-id', 'x-product-id', 'x-integrator-id'];
    private const GRAPH_HEADERS = ['authorization', 'content-type'];
    private const PROVIDER_HOSTS = ['api.dropi.co', 'api.mercadopago.com', 'graph.facebook.com', self::MEDIA_HOST];

    public static function register(): void
    {
        if (!defined('BAKATA_COMMERCE_PROXY_CONFIG')) {
            return;
        }
        add_filter('pre_http_request', [self::class, 'request'], PHP_INT_MAX, 3);
    }

    /**
     * Exact provider read policy. Host, scheme, port, authority and query are
     * part of the decision; provider mutations are never allowlisted here.
     */
    public static function allowed(string $url, string $method): bool
    {
        $parts = parse_url($url);
        if (!is_array($parts)
            || ($parts['scheme'] ?? '') !== 'https'
            || !is_string($parts['host'] ?? null)
            || isset($parts['user']) || isset($parts['pass'])
            || isset($parts['fragment'])
            || (isset($parts['port']) && $parts['port'] !== 443)) {
            return false;
        }
        $method = strtoupper($method);
        $host = $parts['host'];
        $path = $parts['path'] ?? '';
        $query = $parts['query'] ?? null;
        if ($host === 'api.dropi.co') {
            // Catalog reads only. Import, order and product mutations, plus
            // unreviewed reads, stay denied until their semantics and callers
            // are confirmed.
            if ($query !== null) {
                return false;
            }
            if ($method === 'GET'
                && preg_match('~\A/integrations/products/v2/[1-9][0-9]{0,11}\z~D', $path) === 1) {
                return true;
            }
            return in_array($method . ' ' . $path, [
                'GET /integrations/categories/',
                'POST /integrations/products/index',
            ], true);
        }
        if ($host === 'api.mercadopago.com') {
            // Checkout Pro. Creation is one operation under its two documented
            // routes; the reads are the ones the gateway and the reconciliation
            // use. Refunds and account mutations stay denied. TEST- is the
            // public-key prefix, not the TEST environment, and a public key is
            // not a secret.
            if ($method === 'GET' && $query === null && $path === '/users/me') {
                return true;
            }
            // The gateway lists payment methods per site (for example MCO) and
            // the method thumbnails; the settings page reads the seller app.
            if ($method === 'GET' && $query === null
                && (preg_match('~\A/sites/[A-Z]{3}/payment_methods\z~D', $path) === 1
                    || $path === '/v1/asgard/payment-methods'
                    || preg_match('~\A/applications/[1-9][0-9]{0,17}\z~D', $path) === 1)) {
                return true;
            }
            if ($method === 'POST' && $query === null
                && in_array($path, ['/checkout/preferences', '/v1/asgard/preferences'], true)) {
                return true;
            }
            if ($method === 'GET' && $query === null
                && (preg_match('~\A/v1/payments/[1-9][0-9]{0,17}\z~D', $path) === 1
                    || preg_match('~\A/merchant_orders/[1-9][0-9]{0,17}\z~D', $path) === 1)) {
                return true;
            }
            if ($method === 'GET' && $path === '/merchant_orders/search'
                && is_string($query)
                && preg_match('/\Apreference_id=[A-Za-z0-9-]{1,64}\z/D', $query) === 1) {
                return true;
            }
            // Credential validation: the bearer token travels in the header (no
            // query), or one validated public key in the query.
            if ($method === 'GET' && $path === '/plugins-credentials-wrapper/credentials') {
                return $query === null
                    || preg_match('/\Apublic_key=(?:APP_USR|TEST)-[A-Za-z0-9_-]{8,256}\z/D', $query) === 1;
            }
            return false;
        }
        if ($host === 'graph.facebook.com') {
            return self::graphAllowed($method, $path, $query);
        }
        if ($host === self::MEDIA_HOST) {
            // A signed, short-lived file address that Meta returns; path and
            // query are Meta's. Reading only, and only once WhatsApp is set up.
            return $method === 'GET' && class_exists(\Bakata\Core\WhatsApp\Config::class)
                && (string) \Bakata\Core\WhatsApp\Config::fromWordPress()->get('phone_number_id') !== '';
        }
        return false;
    }

    /**
     * WhatsApp Cloud API: only the calls the plugin makes, for the configured
     * phone number and business account. Of media only the upload to that
     * number and the metadata read of a file it received; deletes and account
     * changes stay denied.
     *
     * This is the only route limit: the gateway authorizes the CONNECT host and
     * cannot see inside the TLS tunnel, as with Dropi and Mercado Pago. Code that
     * holds the proxy credential could reach other routes of an allowed host.
     * The owner accepted this for graph.facebook.com.
     */
    private static function graphAllowed(string $method, string $path, ?string $query): bool
    {
        if (!class_exists(\Bakata\Core\WhatsApp\Config::class)) {
            return false;
        }
        $config = \Bakata\Core\WhatsApp\Config::fromWordPress();
        $version = '/' . $config->get('graph_version') . '/';
        $phone = (string) $config->get('phone_number_id');
        $waba = (string) $config->get('waba_id');
        if ($phone !== '') {
            if ($method === 'POST' && $query === null
                && in_array($path, [$version . $phone . '/messages', $version . $phone . '/media'], true)) {
                return true;
            }
            if ($method === 'GET' && $path === $version . $phone
                && $query === 'fields=whatsapp_business_manager_messaging_limit') {
                return true;
            }
            if ($method === 'GET' && $query === 'phone_number_id=' . $phone
                && str_starts_with($path, $version)
                && preg_match('/\A[0-9]{5,30}\z/D', substr($path, strlen($version))) === 1
                && !in_array(substr($path, strlen($version)), [$phone, $waba], true)) {
                return true;
            }
        }
        return $waba !== '' && $method === 'GET' && $path === $version . $waba . '/message_templates'
            && preg_match('/\Alimit=(?:[1-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|250)'
                . '&fields=name,language,status,category,components,quality_score,id\z/D', (string) $query) === 1;
    }

    /**
     * The only routes an anonymous visitor (a buyer paying with Checkout Pro,
     * or Mercado Pago's payment notification) may use without the shop-manager
     * capability: create the preference, look up the payment and its order, and
     * the read-only payment-method lists shown on page loads. Everything else,
     * including credentials, account reads and every Dropi route, still needs
     * the capability. Exact path, method and no query, like allowed().
     */
    public static function buyerFlowAllowed(string $url, string $method): bool
    {
        if (!self::allowed($url, $method)) {
            return false;
        }
        $parts = parse_url($url);
        if (!is_array($parts) || ($parts['host'] ?? '') !== 'api.mercadopago.com'
            || isset($parts['query'])) {
            return false;
        }
        $method = strtoupper($method);
        $path = $parts['path'] ?? '';
        if ($method === 'POST') {
            return $path === '/v1/asgard/preferences';
        }
        return $method === 'GET'
            && (preg_match('~\A/v1/payments/[1-9][0-9]{0,17}\z~D', $path) === 1
                || preg_match('~\A/merchant_orders/[1-9][0-9]{0,17}\z~D', $path) === 1
                || $path === '/v1/asgard/payment-methods'
                || preg_match('~\A/sites/[A-Z]{3}/payment_methods\z~D', $path) === 1);
    }

    public static function request($preempt, array $args, string $url)
    {
        $denied = static fn () => new \WP_Error('commerce_proxy_denied', 'Commercial request denied.');
        $host = parse_url($url, PHP_URL_HOST);
        // Trailing-dot aliases resolve to the same provider, so they must be
        // intercepted and then denied by the exact-host policy, never bypass it.
        $provider = is_string($host) ? match (rtrim(strtolower($host), '.')) {
            'api.dropi.co' => 'dropi',
            'api.mercadopago.com' => 'mercadopago',
            'graph.facebook.com' => 'meta',
            self::MEDIA_HOST => 'meta-media',
            default => null,
        } : null;
        if ($provider === null) {
            // libcurl normalizes forms such as https:/api.dropi.co/x, an
            // over-long port or a fullwidth host. Never hand those to a
            // direct transport: deny anything that still names a provider.
            return self::authorityLooksLikeProvider($url) ? $denied() : $preempt;
        }
        // Preserve denials from earlier guards; never replace them with live I/O.
        if ($preempt instanceof \WP_Error) {
            return $preempt;
        }
        // A preempted success must not bypass this adapter's policy either.
        if ($preempt !== false) {
            return $denied();
        }
        $method = strtoupper((string) ($args['method'] ?? 'GET'));
        if (!self::allowed($url, $method)
            // WhatsApp is sent from WP-Cron, with no user: its exact routes and
            // the access token the caller must hold are the control.
            || (!str_starts_with($provider, 'meta') && !current_user_can('manage_woocommerce') && !self::buyerFlowAllowed($url, $method))
            || (!function_exists('curl_init') && !function_exists(__NAMESPACE__ . '\\curl_init'))
            || !defined('CURLPROXY_HTTPS')) {
            return $denied();
        }
        $config = self::config();
        if ($config === null) {
            return $denied();
        }
        $headers = self::requestHeaders($args['headers'] ?? [], $provider);
        if ($headers === null) {
            return $denied();
        }
        // The media host answers only the holder of the access token.
        if ($provider === 'meta-media' && preg_grep('/\AAuthorization: Bearer ./i', $headers) === []) {
            return $denied();
        }
        $body = $args['body'] ?? '';
        $maxRequestBody = self::isMediaUpload($url, $method) ? self::MAX_UPLOAD_REQUEST_BODY : self::MAX_REQUEST_BODY;
        if (!is_string($body) || strlen($body) > $maxRequestBody
            || ($method === 'GET' && $body !== '')) {
            return $denied();
        }
        // Preserve WordPress HTTP API's actual caller identity and Requests
        // transport. Never fabricate a browser identity or forward cookies.
        $userAgent = $args['user-agent']
            ?? ('WordPress/' . get_bloginfo('version') . '; ' . get_bloginfo('url'));
        if (!is_string($userAgent) || $userAgent === '' || strlen($userAgent) > 512
            || preg_match('/[\x00-\x1f\x7f]/', $userAgent) === 1) {
            return $denied();
        }
        // Deliberately ignore $args['sslverify'] and $args['redirection']: the
        // vendor's HTTP arguments cannot weaken TLS or enable redirects here.
        return self::transport($config, $url, $method, $headers, $body, $userAgent);
    }

    private static function config(): ?array
    {
        if (!defined('BAKATA_COMMERCE_PROXY_CONFIG')) {
            return null;
        }
        $file = constant('BAKATA_COMMERCE_PROXY_CONFIG');
        if (!is_string($file) || !is_file($file) || !is_readable($file)) {
            return null;
        }
        $config = json_decode((string) file_get_contents($file), true);
        if (!is_array($config)
            || ($config['proxy'] ?? '') !== self::PROXY
            || !is_string($config['credential'] ?? null)
            || !str_starts_with($config['credential'], self::PROXY_CREDENTIAL_PREFIX)
            || strlen($config['credential']) === strlen(self::PROXY_CREDENTIAL_PREFIX)
            || preg_match('/[\x00-\x1f\x7f]/', $config['credential']) === 1
            || !self::readablePem($config['proxy_ca'] ?? null)
            || !self::readablePem($config['provider_ca'] ?? null)) {
            return null;
        }
        return $config;
    }

    private static function readableFile(mixed $path): bool
    {
        return is_string($path) && $path !== '' && is_file($path) && is_readable($path);
    }

    /** A readable, bounded file with at least one structurally valid PEM certificate. */
    private static function readablePem(mixed $path): bool
    {
        if (!self::readableFile($path)) {
            return false;
        }
        $contents = file_get_contents($path);
        if (!is_string($contents) || $contents === '' || strlen($contents) > self::MAX_CA_BYTES) {
            return false;
        }
        $count = preg_match_all(
            '/-----BEGIN CERTIFICATE-----\s*(.*?)\s*-----END CERTIFICATE-----/s',
            $contents,
            $matches
        );
        if (!is_int($count) || $count < 1) {
            return false;
        }
        foreach ($matches[1] as $encoded) {
            $decoded = base64_decode((string) preg_replace('/\s+/', '', $encoded), true);
            if ($decoded === false || $decoded === '') {
                return false;
            }
        }
        return true;
    }

    /** @return list<string>|null */
    private static function requestHeaders(mixed $input, string $provider): ?array
    {
        $allowed = match ($provider) {
            'dropi' => self::DROPI_HEADERS,
            'mercadopago' => self::MERCADO_PAGO_HEADERS,
            'meta' => self::GRAPH_HEADERS,
            'meta-media' => ['authorization'],
        };
        if (!is_iterable($input)) {
            return null;
        }
        $headers = [];
        foreach ($input as $name => $value) {
            if (!is_string($name) || !is_scalar($value)) {
                return null;
            }
            $value = (string) $value;
            if (!in_array(strtolower($name), $allowed, true)
                || strlen($value) > self::MAX_HEADER_VALUE
                || preg_match('/[\x00-\x1f\x7f]/', $name . $value) === 1) {
                return null;
            }
            $headers[] = $name . ': ' . $value;
        }
        return $headers;
    }

    /**
     * Detect a provider authority in URLs that parse_url cannot attribute.
     * Normalization only ever denies: backslashes are treated as separators,
     * percent escapes are decoded (bounded), userinfo is discarded, fullwidth
     * ASCII and dot variants are folded before lowercasing, and a remaining
     * non-ASCII skeleton is compared too. Ambiguous input (invalid escapes,
     * controls, excessive encoding) is denied rather than passed.
     */
    private static function authorityLooksLikeProvider(string $url): bool
    {
        $url = str_replace('\\', '/', $url);
        if (preg_match('~\Ahttps?:/*([^/?#]*)~i', $url, $match) !== 1) {
            return false;
        }
        $authority = $match[1];
        for ($round = 0; $round <= 3; ++$round) {
            // Clients trim surrounding spaces; controls or inner spaces make
            // the authority unattributable.
            $candidate = trim($authority, " \t");
            if (preg_match('/[\x00-\x1f\x7f]/', $candidate) === 1) {
                return true;
            }
            // Decoding can introduce separators or userinfo: re-split them.
            $candidate = explode('/', str_replace('\\', '/', $candidate), 2)[0];
            $at = strrpos($candidate, '@');
            if ($at !== false) {
                $candidate = substr($candidate, $at + 1);
            }
            if (str_starts_with($candidate, '[')) {
                return false; // IPv6 literal, never a provider DNS name
            }
            $host = rtrim(explode(':', $candidate, 2)[0], '.');
            if (self::isProviderHost($host)) {
                return true;
            }
            if ($round === 3 || !str_contains($authority, '%')) {
                break;
            }
            if (preg_match('/%(?![0-9A-Fa-f]{2})/', $authority) === 1) {
                return true;
            }
            $authority = rawurldecode($authority);
        }
        // Anything still escaped after the bounded decoding is ambiguous.
        return str_contains($authority, '%');
    }

    private static function isProviderHost(string $host): bool
    {
        static $fold = null;
        if ($fold === null) {
            $ascii = '!"#$%&\'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~';
            $wide = '';
            for ($index = 0; $index < strlen($ascii); ++$index) {
                $code = ord($ascii[$index]) + 0xFEE0;
                $wide .= chr(0xE0 | ($code >> 12))
                    . chr(0x80 | (($code >> 6) & 0x3F))
                    . chr(0x80 | ($code & 0x3F));
            }
            $fold = array_combine(str_split($wide, 3), str_split($ascii))
                + [
                    "\u{3002}" => '.', "\u{FF61}" => '.',
                    "\u{2024}" => '.', "\u{FE52}" => '.',
                ];
        }
        // Fold first, then lowercase: fullwidth capitals are not ASCII-lowerable.
        $folded = strtolower(strtr($host, $fold));
        if (in_array($folded, self::PROVIDER_HOSTS, true)) {
            return true;
        }
        // A remaining non-ASCII character may be ignorable or mapped by IDNA.
        // Compare its ASCII skeleton; only a provider match is denied.
        $skeleton = preg_replace('/[^\x00-\x7f]/', '', $folded);
        return in_array($skeleton, self::PROVIDER_HOSTS, true);
    }

    /** Meaningful only after allowed(), which admits the configured number's route alone. */
    private static function isMediaUpload(string $url, string $method): bool
    {
        return $method === 'POST' && parse_url($url, PHP_URL_HOST) === 'graph.facebook.com'
            && str_ends_with((string) parse_url($url, PHP_URL_PATH), '/media');
    }

    private static function responseBodyLimit(string $url, string $method): int
    {
        if (parse_url($url, PHP_URL_HOST) === self::MEDIA_HOST) {
            return self::MAX_MEDIA_RESPONSE_BODY;
        }
        if (strtoupper($method) !== 'POST') {
            return self::MAX_RESPONSE_BODY;
        }
        $parts = parse_url($url);
        // Exact endpoint only: defense in depth behind allowed(), which
        // already denies scheme/port/query/userinfo/fragment variants.
        if (!is_array($parts)
            || ($parts['scheme'] ?? '') !== 'https'
            || ($parts['host'] ?? '') !== 'api.dropi.co'
            || isset($parts['user']) || isset($parts['pass'])
            || isset($parts['query']) || isset($parts['fragment'])
            || (isset($parts['port']) && $parts['port'] !== 443)
            || ($parts['path'] ?? '') !== self::PRODUCTS_INDEX_PATH) {
            return self::MAX_RESPONSE_BODY;
        }
        return self::MAX_PRODUCTS_INDEX_RESPONSE_BODY;
    }

    /** Path only: never log a query, userinfo, credential or body. */
    private static function endpointLabel(string $url): string
    {
        $path = parse_url($url, PHP_URL_PATH);
        if (!is_string($path) || $path === '') {
            return 'unknown';
        }
        $path = (string) preg_replace('/[\x00-\x1f\x7f\s]/', '', $path);
        $path = substr($path, 0, 128);
        return $path === '' ? 'unknown' : $path;
    }

    /**
     * Metrics-only completion/overflow line. Body bytes are the decompressed
     * bytes accepted by the write callback (never the body itself).
     */
    private static function logTransportMetrics(
        string $url,
        mixed $handle,
        int $bodyBytes,
        int $limit,
        bool $overflow
    ): void {
        $httpCode = 0;
        $errno = 0;
        $sizeDownload = 0.0;
        $timeTotal = 0.0;
        try {
            if (function_exists('curl_errno') || function_exists(__NAMESPACE__ . '\\curl_errno')) {
                $errno = (int) curl_errno($handle);
            }
            if (defined('CURLINFO_RESPONSE_CODE')) {
                $httpCode = (int) curl_getinfo($handle, CURLINFO_RESPONSE_CODE);
            }
            if (defined('CURLINFO_SIZE_DOWNLOAD')) {
                $sizeDownload = (float) curl_getinfo($handle, CURLINFO_SIZE_DOWNLOAD);
            }
            if (defined('CURLINFO_TOTAL_TIME')) {
                $timeTotal = (float) curl_getinfo($handle, CURLINFO_TOTAL_TIME);
            }
        } catch (\Throwable $ignored) {
            // Fall through with the metrics gathered so far.
        }
        $line = sprintf(
            'bakata_catalog_proxy_response path=%s http_code=%d errno=%d body_bytes=%d size_download=%.6F time_total=%.6F overflow=%d limit=%d',
            self::endpointLabel($url),
            $httpCode,
            $errno,
            $bodyBytes,
            $sizeDownload,
            $timeTotal,
            $overflow ? 1 : 0,
            $limit
        );
        try {
            error_log($line);
        } catch (\Throwable $ignored) {
            // Logging must never change the transport result.
        }
    }

    private static function transport(
        array $config,
        string $url,
        string $method,
        array $headers,
        string $body,
        string $userAgent
    ) {
        $responseBody = '';
        $responseHeaders = [];
        $headerBytes = 0;
        $maxResponseBody = self::responseBodyLimit($url, $method);
        $responseOverflow = false;
        $handle = curl_init($url);
        if ($handle === false) {
            return new \WP_Error('commerce_proxy_transport', 'Commercial TLS transport failed.');
        }
        try {
            if (!curl_setopt_array($handle, [
                CURLOPT_PROXY => $config['proxy'],
                CURLOPT_PROXYTYPE => CURLPROXY_HTTPS,
                CURLOPT_PROXYAUTH => CURLAUTH_BASIC,
                CURLOPT_PROXYUSERPWD => $config['credential'],
                CURLOPT_NOPROXY => '',
                // Proxy leg: verified against the C1 CA, never below TLS 1.2.
                CURLOPT_PROXY_SSL_VERIFYPEER => true,
                CURLOPT_PROXY_SSL_VERIFYHOST => 2,
                CURLOPT_PROXY_CAINFO => $config['proxy_ca'],
                CURLOPT_PROXY_SSLVERSION => CURL_SSLVERSION_TLSv1_2,
                // Origin leg: verified against the provider trust store.
                CURLOPT_SSL_VERIFYPEER => true,
                CURLOPT_SSL_VERIFYHOST => 2,
                CURLOPT_CAINFO => $config['provider_ca'],
                CURLOPT_PROTOCOLS => CURLPROTO_HTTPS,
                CURLOPT_REDIR_PROTOCOLS => CURLPROTO_HTTPS,
                // Never negotiate below TLS 1.2 with the origin.
                CURLOPT_SSLVERSION => CURL_SSLVERSION_TLSv1_2,
                CURLOPT_FOLLOWLOCATION => false,
                CURLOPT_MAXREDIRS => 0,
                CURLOPT_CONNECTTIMEOUT => 5,
                CURLOPT_TIMEOUT => match (true) {
                    parse_url($url, PHP_URL_HOST) === self::MEDIA_HOST => self::MEDIA_TIMEOUT,
                    self::isMediaUpload($url, $method) => self::UPLOAD_TIMEOUT,
                    default => self::TIMEOUT,
                },
                CURLOPT_CUSTOMREQUEST => $method,
                CURLOPT_HTTPHEADER => $headers,
                CURLOPT_USERAGENT => $userAgent,
                CURLOPT_HTTP_VERSION => CURL_HTTP_VERSION_1_1,
                CURLOPT_ENCODING => '',
                CURLOPT_SUPPRESS_CONNECT_HEADERS => true,
                CURLOPT_WRITEFUNCTION => static function ($curl, string $data) use (&$responseBody, &$responseOverflow, $maxResponseBody): int {
                    // Abort during reception/decompression: returning 0 stops
                    // libcurl instead of accumulating past the endpoint cap.
                    if (strlen($responseBody) + strlen($data) > $maxResponseBody) {
                        $responseOverflow = true;
                        return 0;
                    }
                    $responseBody .= $data;
                    return strlen($data);
                },
                CURLOPT_HEADERFUNCTION => static function ($curl, string $line) use (&$responseHeaders, &$headerBytes): int {
                    $headerBytes += strlen($line);
                    if ($headerBytes > self::MAX_RESPONSE_HEADERS) {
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
            if (in_array($method, ['POST', 'PUT'], true)
                && !curl_setopt($handle, CURLOPT_POSTFIELDS, $body)) {
                return new \WP_Error('commerce_proxy_transport', 'Commercial TLS transport configuration failed.');
            }
            if (curl_exec($handle) === false) {
                if ($responseOverflow) {
                    self::logTransportMetrics($url, $handle, strlen($responseBody), $maxResponseBody, true);
                    // A file over the limit is told apart, so it is not asked for again.
                    if (parse_url($url, PHP_URL_HOST) === self::MEDIA_HOST
                        && (int) curl_getinfo($handle, CURLINFO_RESPONSE_CODE) === 200) {
                        return new \WP_Error('commerce_proxy_media_too_large', 'Media file over the size limit.');
                    }
                }
                return new \WP_Error('commerce_proxy_transport', 'Commercial TLS transport failed.');
            }
            $status = (int) curl_getinfo($handle, CURLINFO_RESPONSE_CODE);
            if ($status < 100) {
                self::logTransportMetrics($url, $handle, strlen($responseBody), $maxResponseBody, $responseOverflow);
                return new \WP_Error('commerce_proxy_transport', 'Commercial TLS transport failed.');
            }
            self::logTransportMetrics($url, $handle, strlen($responseBody), $maxResponseBody, $responseOverflow);
            return [
                'headers' => $responseHeaders,
                'body' => $responseBody,
                'response' => ['code' => $status, 'message' => get_status_header_desc($status)],
                'cookies' => [],
                'filename' => null,
            ];
        } catch (\Throwable $error) {
            if ($responseOverflow) {
                self::logTransportMetrics($url, $handle, strlen($responseBody), $maxResponseBody, true);
            }
            // Never expose credentials or raw transport errors in WordPress.
            return new \WP_Error('commerce_proxy_transport', 'Commercial TLS transport failed.');
        } finally {
            curl_close($handle);
        }
    }
}
