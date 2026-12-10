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
ck(Access::host_is_external(true,'api.dropi.co',$url,static fn():bool=>true)===false,
   'connector host allowed by the external-host filter');
ck(Access::host_is_external(true,'api.dropi.co',$url,static fn():bool=>false)===true,
   'other caller still external');
ck(Access::host_is_external(false,'api.dropi.co',$url,static fn():bool=>false)===false,
   'prior false preserved');
ck(Access::host_is_external(true,'api.dropi.co',"http://api.dropi.co/integrations/categories/",
    static fn():bool=>true)===true,'plain http still external');
ck(Access::host_is_external(true,'api.dropi.co','https://api.dropi.co/other',
    static fn():bool=>true)===true,'non-integration path still external');
ck(Access::host_is_external(true,'example.com',$url,static fn():bool=>true)===true,
   'other host untouched');
Access::register();
ck(defined('WP_ACCESSIBLE_HOSTS') && WP_ACCESSIBLE_HOSTS==='api.dropi.co','exact host allowlist');
ck(count($GLOBALS['filters'])===2,'two early guards registered');
ck($GLOBALS['filters'][0][0]==='pre_http_request' && $GLOBALS['filters'][0][2]===1,
   'pre-request guard registered first');
ck($GLOBALS['filters'][1][0]==='http_request_host_is_external' && $GLOBALS['filters'][1][2]===1,
   'external-host guard registered');
echo "Provider HTTP access guard PASS\n";
