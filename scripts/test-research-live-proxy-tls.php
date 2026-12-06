<?php
declare(strict_types=1);
// Mounted only in disposable hosted CI. Never shipped in live image.
require '/opt/bakata/live-catalog-proxy.php';
function ck($v){if(!$v)throw new RuntimeException('Nested TLS rehearsal failed');}
// No IPv4 default route in the client namespace; target DNS is mapped to
// localhost by the lab. Never send any packets to an external address.
foreach(file('/proc/net/route',FILE_IGNORE_NEW_LINES) as $line) {
    $fields=preg_split('/\s+/',trim($line));
    ck(($fields[1]??'')!=='00000000');
}
if(is_readable('/proc/net/ipv6_route')){
    foreach(file('/proc/net/ipv6_route',FILE_IGNORE_NEW_LINES) as $line){
        $fields=preg_split('/\s+/',trim($line));
        if(($fields[0]??'')===str_repeat('0',32) && ($fields[1]??'')==='00') ck(($fields[9]??'')==='lo');
    }
}
// DNS and numeric TCP reachability across the two isolated bridges.
$upstream=getenv('BAKATA_CI_UPSTREAM_IP');
$private=getenv('BAKATA_CI_PRIVATE_IP');
ck(filter_var($upstream,FILTER_VALIDATE_IP,FILTER_FLAG_IPV4)!==false);
ck(filter_var($private,FILTER_VALIDATE_IP,FILTER_FLAG_IPV4)!==false);
ck(gethostbyname('proxy.research.invalid')===$private);
ck(gethostbyname('upstream.research.invalid')==='upstream.research.invalid');
$direct=@stream_socket_client('tcp://'.$upstream.':9443',$errno,$errstr,2);
if(is_resource($direct)){fclose($direct);ck(false);}
$url='https://api.dropi.co/integrations/products/index';
$opts=BakataLiveCatalogProxy::options('/run/bakata-proxy-client');
function request($url,$opts){
    $h=curl_init($url);
    ck(curl_setopt_array($h,$opts+[CURLOPT_RETURNTRANSFER=>true,CURLOPT_TIMEOUT=>8,CURLOPT_CONNECTTIMEOUT=>3,CURLOPT_CAINFO=>'/lab-trust/upstream.pem']));
    $body=curl_exec($h);$code=curl_getinfo($h,CURLINFO_RESPONSE_CODE);curl_close($h);
    return [$body,$code];
}
// Direct access must fail; use explicit proxy='' and local host mapping.
ck(request($url,[CURLOPT_PROXY=>'',CURLOPT_SSL_VERIFYPEER=>true,CURLOPT_SSL_VERIFYHOST=>2])[0]===false);
// A client without a certificate must not consume the sole reservation.
$bad=$opts;unset($bad[CURLOPT_PROXY_SSLCERT],$bad[CURLOPT_PROXY_SSLKEY]);
ck(request($url,$bad)[0]===false);
ck(request($url,$opts)===['synthetic-tls-ok',200]);
// Second tunnel for same reserved page is denied.
ck(request($url,$opts)[0]===false);
echo "Two isolated bridges, scoped DNS, numeric TCP denial, nested TLS, mTLS client denial and no replay PASS; provider calls zero.\n";
