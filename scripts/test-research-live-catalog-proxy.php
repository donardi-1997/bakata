<?php
declare(strict_types=1);
require __DIR__.'/../infra/research-worker/live-catalog-proxy.php';
function ck($ok){if(!$ok)throw new RuntimeException('Proxy policy test failed');}
$dir=sys_get_temp_dir().'/bk-proxy-test-'.bin2hex(random_bytes(8));mkdir($dir,0700);
try {
    $blocked=false;
    try { BakataLiveCatalogProxy::options($dir); } catch(RuntimeException $e) {$blocked=true;}
    ck($blocked);
    foreach(['ca.pem','client.pem','client.key'] as $name)file_put_contents($dir.'/'.$name,'synthetic-not-a-cert');
    // Test option construction without connecting. Real TLS is separate.
    if(extension_loaded('curl') && defined('CURLPROXY_HTTPS')){
        $o=BakataLiveCatalogProxy::options($dir);
        ck($o[CURLOPT_PROXY]==='https://proxy.research.invalid:8443' && $o[CURLOPT_PROXYTYPE]===CURLPROXY_HTTPS);
        ck($o[CURLOPT_PROXY_SSL_VERIFYPEER]===true && $o[CURLOPT_PROXY_SSL_VERIFYHOST]===2);
        ck($o[CURLOPT_SSL_VERIFYPEER]===true && $o[CURLOPT_SSL_VERIFYHOST]===2 && $o[CURLOPT_NOPROXY]==='');
        ck($o[CURLOPT_FOLLOWLOCATION]===false && $o[CURLOPT_PROXY_SSLKEY]===$dir.'/client.key');
    } else { throw new RuntimeException('cURL required for proxy policy test'); }
    unlink($dir.'/client.key');symlink($dir.'/client.pem',$dir.'/client.key');
    $blocked=false;
    try {BakataLiveCatalogProxy::options($dir);}catch(RuntimeException $e){$blocked=true;}
    ck($blocked);
    echo "Proxy mTLS options and missing/symlink PKI denials PASS; no network.\n";
} finally {foreach(glob($dir.'/*') as $file)unlink($file);rmdir($dir);}
