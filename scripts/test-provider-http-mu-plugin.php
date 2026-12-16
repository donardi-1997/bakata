<?php
declare(strict_types=1);
define('ABSPATH', __DIR__.'/../');

final class WP_Error
{
    public function __construct(public string $code='', public string $message='',
                                public mixed $data=null) {}
}

function add_filter(string $hook, mixed $callback, int $priority=10, int $args=1): void
{
    $GLOBALS['provider_filters'][]=[$hook,$callback,$priority,$args];
}

function ck(bool $ok, string $label): void
{
    if (!$ok) throw new RuntimeException('Assertion failed: '.$label);
}

require __DIR__.'/../infra/research-worker/mu-plugins/bakata-provider-http.php';

ck(defined('WP_ACCESSIBLE_HOSTS') && WP_ACCESSIBLE_HOSTS==='api.dropi.co', 'exact host allowlist');
ck(count($GLOBALS['provider_filters'])===1, 'single filter registered');
[$hook,$guard,$priority,$args]=$GLOBALS['provider_filters'][0];
ck($hook==='pre_http_request' && $priority===1 && $args===3, 'early guard contract');

$url='https://api.dropi.co/integrations/categories/';
ck($guard(false,[],$url) instanceof WP_Error,'non-connector caller denied');
ck($guard(false,[],'https://example.com/integrations/x')===false,'other hosts untouched');
ck($guard(new WP_Error('prior'),[],$url) instanceof WP_Error,'prior response preserved');
ck($guard(false,[],'http://api.dropi.co/integrations/categories/') instanceof WP_Error,
   'plain http from non-connector denied');
echo "Provider HTTP mu-plugin guard PASS\n";
