<?php
declare(strict_types=1);
// Dedicated live image only. Network isolation remains independently required.
final class BakataLiveCatalogProxy
{
    private bool $used=false;
    public static function options(string $dir): array
    {
        $files=[];
        foreach (['ca.pem','client.pem','client.key'] as $name) {
            $path=$dir.'/'.$name;
            if (!is_file($path) || is_link($path) || !is_readable($path)
                || filesize($path)<1 || filesize($path)>65536) {
                throw new RuntimeException('Proxy identity unavailable.');
            }
            $files[$name]=$path;
        }
        foreach (['CURLOPT_PROXY','CURLOPT_PROXYTYPE','CURLPROXY_HTTPS',
            'CURLOPT_PROXY_CAINFO','CURLOPT_PROXY_SSLCERT','CURLOPT_PROXY_SSLKEY',
            'CURLOPT_PROXY_SSL_VERIFYPEER','CURLOPT_PROXY_SSL_VERIFYHOST',
            'CURLOPT_HTTPPROXYTUNNEL','CURLOPT_NOPROXY','CURLOPT_SSL_VERIFYPEER',
            'CURLOPT_SSL_VERIFYHOST','CURLOPT_FOLLOWLOCATION','CURLOPT_VERBOSE',
            'CURLOPT_FRESH_CONNECT','CURLOPT_FORBID_REUSE'] as $symbol) {
            if (!defined($symbol)) throw new RuntimeException('HTTPS proxy support unavailable.');
        }
        return [
            CURLOPT_PROXY=>'https://proxy.research.invalid:8443',
            CURLOPT_PROXYTYPE=>CURLPROXY_HTTPS,
            CURLOPT_PROXY_CAINFO=>$files['ca.pem'],
            CURLOPT_PROXY_SSLCERT=>$files['client.pem'],
            CURLOPT_PROXY_SSLKEY=>$files['client.key'],
            CURLOPT_PROXY_SSL_VERIFYPEER=>true,
            CURLOPT_PROXY_SSL_VERIFYHOST=>2,
            CURLOPT_HTTPPROXYTUNNEL=>true,
            CURLOPT_NOPROXY=>'',
            CURLOPT_SSL_VERIFYPEER=>true,
            CURLOPT_SSL_VERIFYHOST=>2,
            CURLOPT_FOLLOWLOCATION=>false,
            CURLOPT_VERBOSE=>false,
            CURLOPT_FRESH_CONNECT=>true,
            CURLOPT_FORBID_REUSE=>true
        ];
    }
    public function configure($handle,$args,$url): void
    {
        $gate=$GLOBALS['bakata_live_catalog_http_gate']??null;
        if ($this->used || !$gate instanceof BakataLiveCatalogHttpGate
            || $gate->admitted()!==1 || $url!=='https://api.dropi.co/integrations/products/index'
            || !is_array($args) || ($args['sslverify']??null)!==true
            || ($args['redirection']??null)!==0 || getenv('SSLKEYLOGFILE')!==false) {
            throw new RuntimeException('Catalog proxy request denied.');
        }
        $this->used=true;
        if (!curl_setopt_array($handle,self::options('/run/bakata-proxy-client'))) {
            throw new RuntimeException('Catalog proxy configuration failed.');
        }
    }
    public function used(): bool {return $this->used;}
    public function install(): void
    {
        if (!extension_loaded('curl') || !defined('CURL_VERSION_HTTPS_PROXY')
            || !(curl_version()['features'] & CURL_VERSION_HTTPS_PROXY)) {
            throw new RuntimeException('HTTPS proxy unavailable.');
        }
        self::options('/run/bakata-proxy-client');
        add_action('http_api_curl',[$this,'configure'],PHP_INT_MAX,3);
    }
}
