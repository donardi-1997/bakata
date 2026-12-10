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
    public const METHODS=['GET','HEAD','POST','PUT','PATCH','DELETE'];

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
        if (parse_url($url,PHP_URL_HOST)!==self::HOST) return $args;
        $args['sslverify']=true;
        $args['redirection']=0;
        return $args;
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
