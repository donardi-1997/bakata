<?php
declare(strict_types=1);
namespace Bakata\Core\Suppliers;

/**
 * Narrow HTTP access for the commercial Dropi connector.
 *
 * WordPress blocks every external request. Only the provider host becomes
 * accessible, and a pre-request guard rejects callers outside the reviewed
 * connector and paths other than /integrations/ over HTTPS. The isolated
 * Intelligence reader does not use WordPress HTTP and is unaffected.
 */
final class ProviderHttpAccess
{
    public const HOST='api.dropi.co';
    public const CONNECTOR='/plugins/wc-dropi-integration/';
    public const PATH_PREFIX='/integrations/';
    public const PRODUCTS_INDEX_PATH='/integrations/products/index';
    public const METHODS=['GET','HEAD','POST','PUT','PATCH','DELETE'];
    private const MAX_CATEGORY_BODY_BYTES=65536;

    public static function register(): void
    {
        if (!defined('WP_ACCESSIBLE_HOSTS')) define('WP_ACCESSIBLE_HOSTS',self::HOST);
        add_filter('pre_http_request',[self::class,'guard'],1,3);
        add_filter('http_request_args',[self::class,'harden_args'],1,2);
    }

    /** Keep the global block for every caller except the authorized connector. */
    public static function guard(mixed $pre,array $args,string $url,?callable $origin=null): mixed
    {
        if (parse_url($url,PHP_URL_HOST)!==self::HOST) return $pre;
        if ($pre!==false) return $pre;
        $origin=$origin ?? [self::class,'fromConnector'];
        if ($origin()!==true) {
            return new \WP_Error('bakata_provider_http_denied',
                'HTTP externo reservado al conector comercial autorizado.',['status'=>403]);
        }
        $scheme=parse_url($url,PHP_URL_SCHEME);
        $path=parse_url($url,PHP_URL_PATH) ?: '';
        if ($scheme!=='https' || !str_starts_with($path,self::PATH_PREFIX)) {
            return new \WP_Error('bakata_provider_http_denied',
                'Ruta de proveedor no autorizada.',['status'=>403]);
        }
        $port=parse_url($url,PHP_URL_PORT);
        if ($port!==null && (int)$port!==443) {
            return new \WP_Error('bakata_provider_http_denied',
                'Puerto de proveedor no autorizado.',['status'=>403]);
        }
        if (parse_url($url,PHP_URL_USER)!==null || parse_url($url,PHP_URL_PASS)!==null) {
            return new \WP_Error('bakata_provider_http_denied',
                'Credenciales embebidas en URL no autorizadas.',['status'=>403]);
        }
        $method=strtoupper($args['method'] ?? 'GET');
        if (!in_array($method,self::METHODS,true)) {
            return new \WP_Error('bakata_provider_http_denied',
                'Método de proveedor no autorizado.',['status'=>403]);
        }
        if (array_key_exists('sslverify',$args) && $args['sslverify']===false) {
            return new \WP_Error('bakata_provider_http_denied',
                'TLS sin verificación no autorizado.',['status'=>403]);
        }
        if ((int)($args['redirection'] ?? 0) > 0) {
            return new \WP_Error('bakata_provider_http_denied',
                'Redirecciones de proveedor no autorizadas.',['status'=>403]);
        }
        return $pre;
    }

    /** Keep TLS verification and prevent redirect-based egress for the provider. */
    public static function harden_args(array $args,string $url): array
    {
        if (!self::isProviderHost($url)) return $args;
        $args['sslverify']=true;
        $args['redirection']=0;
        try {
            // The deployed vendor tree lacks the
            // wc_dropi_products_request_data apply_filters call site, so
            // numeric category ids in this POST never reach the Core
            // subscriber; rewrite them here instead. Coexistence: if a
            // builder vendor carrying the hook is deployed later, names
            // pass through unchanged. Recursion-safe by scope: map
            // resolution only issues vendor-probe / GET categories reads,
            // which never match this products/index POST scope.
            if (!self::isProductsIndexPost($args,$url)) return $args;
            $body=$args['body'] ?? null;
            if (!is_string($body) || !self::bodyHasNumericCategory($body)) return $args;
            $map=self::resolveCategoryMapForPayload();
            if ($map===null || $map===[]) return $args;
            return self::rewriteCategoryBody($args,$url,$map);
        } catch (\Throwable) {
            return $args;
        }
    }

    private static function resolveCategoryMapForPayload(): ?array
    {
        $filterClass='Bakata\\Core\\Commerce\\DropifyCategoryNameFilter';
        if (!class_exists($filterClass) || !method_exists($filterClass,'categoryMapForPayload')) {
            return null;
        }
        $map=$filterClass::categoryMapForPayload();
        return is_array($map) && $map!==[] ? $map : null;
    }

    private static function isProviderHost(string $url): bool
    {
        $host=parse_url($url,PHP_URL_HOST);
        if (!is_string($host)) return false;
        return rtrim(strtolower($host),'.')===self::HOST;
    }

    private static function isProductsIndexPost(array $args,string $url): bool
    {
        if (!self::isProviderHost($url)) return false;
        $path=parse_url($url,PHP_URL_PATH);
        if (!is_string($path) || $path!==self::PRODUCTS_INDEX_PATH) return false;
        $method=$args['method'] ?? 'POST';
        if (!is_string($method)) return false;
        return strtoupper($method)==='POST';
    }

    /** True when a JSON body carries at least one numeric category id. */
    public static function bodyHasNumericCategory(string $body): bool
    {
        $decoded=self::decodeCategoryBody($body);
        return $decoded!==null && self::decodedHasNumericCategory($decoded);
    }

    /**
     * Rewrite numeric category ids in an in-scope products/index POST
     * body to names using the injected map. Anything out of scope, an
     * empty/null map, or an unchanged category returns $args exactly
     * as passed (original body bytes preserved); only a changed
     * category re-encodes the body with default json_encode flags.
     * Other args keys are never altered here.
     */
    public static function rewriteCategoryBody(array $args,string $url,?array $map): array
    {
        try {
            if ($map===null || $map===[]) return $args;
            if (!self::isProductsIndexPost($args,$url)) return $args;
            $body=$args['body'] ?? null;
            if (!is_string($body)) return $args;
            $decoded=self::decodeCategoryBody($body);
            if ($decoded===null || !self::decodedHasNumericCategory($decoded)) return $args;
            $result=self::applyCategoryMap($decoded,$map);
            if ($result===$decoded) return $args;
            $encoded=json_encode($result);
            if (!is_string($encoded)) return $args;
            $args['body']=$encoded;
            return $args;
        } catch (\Throwable) {
            return $args;
        }
    }

    private static function decodeCategoryBody(string $body): ?array
    {
        if ($body==='' || strlen($body)>self::MAX_CATEGORY_BODY_BYTES) return null;
        $decoded=json_decode($body,true);
        return is_array($decoded) ? $decoded : null;
    }

    private static function decodedHasNumericCategory(array $decoded): bool
    {
        if (!array_key_exists('category',$decoded) || !is_array($decoded['category'])) return false;
        foreach ($decoded['category'] as $element) {
            if (self::numericCategoryId($element)!==null) return true;
        }
        return false;
    }

    private static function applyCategoryMap(array $data,array $map): array
    {
        $mapperClass='Bakata\\Core\\Commerce\\CategoryNameMapper';
        if (class_exists($mapperClass) && method_exists($mapperClass,'applyMap')) {
            return $mapperClass::applyMap($data,$map);
        }
        // Identical semantics to CategoryNameMapper::applyMap for
        // standalone harnesses where the mapper class is not loaded.
        if (!array_key_exists('category',$data) || !is_array($data['category'])) return $data;
        $changed=false;
        $categories=[];
        foreach ($data['category'] as $key=>$element) {
            $id=self::numericCategoryId($element);
            if ($id!==null && isset($map[$id])) {
                $element=$map[$id];
                $changed=true;
            }
            $categories[$key]=$element;
        }
        if (!$changed) return $data;
        $result=$data;
        $result['category']=$categories;
        return $result;
    }

    /** Normalized id string for an int/digit-string element, else null (mirrors CategoryNameMapper). */
    private static function numericCategoryId(mixed $value): ?string
    {
        if (is_int($value)) {
            return $value>=0 ? (string)$value : null;
        }
        if (!is_string($value)) return null;
        $digits=trim($value);
        if ($digits==='' || !ctype_digit($digits)) return null;
        $digits=ltrim($digits,'0');
        return $digits==='' ? '0' : $digits;
    }

    /** The engine supplies file paths; users cannot forge a backtrace frame. */
    public static function fromConnector(): bool
    {
        foreach (debug_backtrace(DEBUG_BACKTRACE_IGNORE_ARGS,40) as $frame) {
            $file=$frame['file'] ?? '';
            if (str_contains($file,self::CONNECTOR)) return true;
        }
        return false;
    }
}
