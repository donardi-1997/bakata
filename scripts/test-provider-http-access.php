<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/Suppliers/ProviderHttpAccess.php';

use Bakata\Core\Suppliers\ProviderHttpAccess as Access;

final class WP_Error
{
    public function __construct(public string $code='', public string $message='',
                                public mixed $data=null) {}
}

$GLOBALS['filters']=[];
function add_filter(string $hook, mixed $callback, int $priority=10, int $args=1): void
{
    $GLOBALS['filters'][]=[$hook,$callback,$priority,$args];
}

function ck(bool $ok, string $label): void
{
    if (!$ok) throw new RuntimeException('Assertion failed: '.$label);
}

$url='https://api.dropi.co/integrations/categories/';
ck(Access::guard(false,[],$url,static fn():bool=>true)===false,'connector allowed');
ck(Access::guard(false,[],$url,static fn():bool=>false) instanceof WP_Error,'other caller denied');
ck(Access::guard(false,[],'https://example.com/integrations/x',static fn():bool=>false)===false,
   'guard leaves other hosts to the global block');
ck(Access::guard(false,[],"http://api.dropi.co/integrations/categories/",
    static fn():bool=>true) instanceof WP_Error,'plain http denied');
ck(Access::guard(false,[],'https://api.dropi.co/other',static fn():bool=>true) instanceof WP_Error,
   'non-integration path denied');
$prior=new WP_Error('prior');
ck(Access::guard($prior,[],$url,static fn():bool=>true)===$prior,'prior response preserved');
ck(Access::guard(false,['method'=>'POST'],$url,static fn():bool=>true)===false,'POST allowed');
ck(Access::guard(false,['method'=>'TRACE'],$url,static fn():bool=>true) instanceof WP_Error,
   'unexpected method denied');
ck(Access::guard(false,[],'https://api.dropi.co:8443/integrations/categories/',
    static fn():bool=>true) instanceof WP_Error,'alternate port denied');
ck(Access::guard(false,[],'https://user:pass@api.dropi.co/integrations/categories/',
    static fn():bool=>true) instanceof WP_Error,'embedded credentials denied');
ck(Access::guard(false,['sslverify'=>false],$url,static fn():bool=>true) instanceof WP_Error,
   'unverified TLS denied');
ck(Access::guard(false,['redirection'=>5],$url,static fn():bool=>true) instanceof WP_Error,
   'provider redirects denied');
$hardened=Access::harden_args(['sslverify'=>false,'redirection'=>5,'method'=>'GET'],$url);
ck($hardened['sslverify']===true && $hardened['redirection']===0,'TLS kept and redirects disabled');
$other=Access::harden_args(['sslverify'=>false,'redirection'=>5],'https://example.com/');
ck($other['sslverify']===false && $other['redirection']===5,'other hosts untouched');
Access::register();
ck(defined('WP_ACCESSIBLE_HOSTS') && WP_ACCESSIBLE_HOSTS==='api.dropi.co','exact host allowlist');
ck(count($GLOBALS['filters'])===2,'two early guards registered');
ck($GLOBALS['filters'][0][0]==='pre_http_request' && $GLOBALS['filters'][0][2]===1,
   'pre-request guard registered first');
ck($GLOBALS['filters'][1][0]==='http_request_args' && $GLOBALS['filters'][1][2]===1
   && $GLOBALS['filters'][1][3]===2,'request-args hardening registered');
echo "Provider HTTP access guard PASS\n";
