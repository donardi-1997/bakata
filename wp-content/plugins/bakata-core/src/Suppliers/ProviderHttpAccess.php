<?php
declare(strict_types=1);
namespace Bakata\Core\Suppliers;

/**
 * Narrow HTTP access for the commercial Dropi connector.
 *
 * WordPress blocks every external request. Only the provider host becomes
 * accessible, and pre-request guards reject callers outside the reviewed
 * connector and paths other than /integrations/ over HTTPS. The isolated
 * Intelligence reader does not use WordPress HTTP and is unaffected.
 */
final class ProviderHttpAccess
{
    public const HOST='api.dropi.co';
    public const CONNECTOR='/plugins/wc-dropi-integration/';
    public const PATH_PREFIX='/integrations/';

    public static function register(): void
    {
        if (!defined('WP_ACCESSIBLE_HOSTS')) define('WP_ACCESSIBLE_HOSTS',self::HOST);
        add_filter('pre_http_request',[self::class,'guard'],1,3);
        add_filter('http_request_host_is_external',[self::class,'host_is_external'],1,3);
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
        return $pre;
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

    /**
     * Fallback for a runtime that already defined WP_ACCESSIBLE_HOSTS for
     * another provider: only the commercial connector may treat Dropi as local.
     */
    public static function host_is_external(mixed $external,string $host='',string $url='',
                                            ?callable $origin=null): mixed
    {
        if ($host!==self::HOST) return $external;
        $scheme=parse_url($url,PHP_URL_SCHEME);
        $path=parse_url($url,PHP_URL_PATH) ?: '';
        if ($scheme!=='https' || !str_starts_with($path,self::PATH_PREFIX)) return $external;
        $origin=$origin ?? [self::class,'fromConnector'];
        return $origin()===true ? false : $external;
    }
}
