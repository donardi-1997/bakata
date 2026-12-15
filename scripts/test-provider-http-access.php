<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/Suppliers/ProviderHttpAccess.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Commerce/CategoryNameMapper.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Commerce/DropifyCategoryNameFilter.php';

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
$GLOBALS['transients']=[];
$GLOBALS['transient_sets']=[];
function get_transient($key) { return $GLOBALS['transients'][$key] ?? false; }
function set_transient($key, $value, $ttl = 0) {
    $GLOBALS['transients'][$key] = $value;
    $GLOBALS['transient_sets'][] = [$key, $value, $ttl];
    return true;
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

// --- Products/index category body rewrite (pure helpers, injected map). ---
$indexUrl='https://api.dropi.co/integrations/products/index';
$catMap=['1248'=>'Ropa Deportiva','1247'=>'Bisutería'];

// In-scope numeric category (digit-string and int) rewritten to names;
// other args keys untouched, other body keys and their order preserved.
$args=['method'=>'POST','headers'=>['Content-Type'=>'application/json'],'sslverify'=>false,'redirection'=>5,
       'body'=>json_encode(['z'=>1,'category'=>['1248',1247],'a'=>['nested'=>true],'pageSize'=>10])];
ck(Access::bodyHasNumericCategory($args['body'])===true,'detector: numeric category body');
$out=Access::rewriteCategoryBody($args,$indexUrl,$catMap);
$expectedBody=['z'=>1,'category'=>['Ropa Deportiva','Bisutería'],'a'=>['nested'=>true],'pageSize'=>10];
ck(json_decode($out['body'],true)===$expectedBody,'rewrite: numeric ids mapped to names');
ck(array_keys(json_decode($out['body'],true))===['z','category','a','pageSize'],'rewrite: re-encoded key order preserved');
ck($out['body']===json_encode($expectedBody),'rewrite: default-flags re-encoding');
ck($out['method']==='POST' && $out['headers']===$args['headers'] && $out['sslverify']===false && $out['redirection']===5,
   'rewrite: non-body args untouched');

// Name-only category untouched byte-identical (note the preserved space).
$args=['method'=>'POST','body'=>'{"category":["Bisutería"], "pageSize":10}'];
ck(Access::bodyHasNumericCategory($args['body'])===false,'detector: name-only category');
ck(Access::rewriteCategoryBody($args,$indexUrl,$catMap)===$args,'rewrite: name-only body byte-identical');

// Empty/absent/scalar category untouched.
foreach (['{"category":[],"pageSize":10}','{"pageSize":10}','{"category":"1248"}'] as $body) {
    $args=['method'=>'POST','body'=>$body];
    ck(Access::bodyHasNumericCategory($body)===false,'detector: no numeric category');
    ck(Access::rewriteCategoryBody($args,$indexUrl,$catMap)===$args,'rewrite: empty/absent/scalar category untouched');
}

// Non-JSON body untouched.
$args=['method'=>'POST','body'=>'not-json{'];
ck(Access::bodyHasNumericCategory($args['body'])===false,'detector: non-JSON body');
ck(Access::rewriteCategoryBody($args,$indexUrl,$catMap)===$args,'rewrite: non-JSON body untouched');

// Wrong path/host/method untouched even with a numeric category.
$numericBody='{"category":["1248"]}';
foreach ([
    ['method'=>'POST','body'=>$numericBody],
    ['method'=>'GET','body'=>$numericBody],
] as $idx=>$caseArgs) {
    $badUrl=$idx===0 ? 'https://api.dropi.co/integrations/products/other' : $indexUrl;
    ck(Access::rewriteCategoryBody($caseArgs,$badUrl,$catMap)===$caseArgs,'rewrite: wrong path/method untouched');
}
$caseArgs=['method'=>'POST','body'=>$numericBody];
ck(Access::rewriteCategoryBody($caseArgs,'https://example.com/integrations/products/index',$catMap)===$caseArgs,
   'rewrite: wrong host untouched');

// Host normalization and default POST: uppercase/trailing-dot host and
// a missing method are still in scope.
ck(Access::rewriteCategoryBody($caseArgs,'https://API.DROPI.CO./integrations/products/index',$catMap)['body']
   ==='{"category":["Ropa Deportiva"]}','rewrite: normalized host in scope');
ck(json_decode(Access::rewriteCategoryBody(['body'=>$numericBody],$indexUrl,$catMap)['body'],true)
   ===['category'=>['Ropa Deportiva']],'rewrite: missing method defaults to POST');

// Null/empty injected map untouched.
ck(Access::rewriteCategoryBody($caseArgs,$indexUrl,null)===$caseArgs,'rewrite: null map untouched');
ck(Access::rewriteCategoryBody($caseArgs,$indexUrl,[])===$caseArgs,'rewrite: empty map untouched');

// >65536-byte body untouched; exactly 65536 bytes still in scope.
$bigBody='{"category":["1248"],"pad":"'.str_repeat('a',65536).'"}';
$args=['method'=>'POST','body'=>$bigBody];
ck(Access::bodyHasNumericCategory($bigBody)===false && Access::rewriteCategoryBody($args,$indexUrl,$catMap)===$args,
   'rewrite: oversized body untouched');
$prefix='{"category":["1248"],"pad":"';
$suffix='"}';
$exactBody=$prefix.str_repeat('a',65536-strlen($prefix)-strlen($suffix)).$suffix;
ck(strlen($exactBody)===65536 && Access::bodyHasNumericCategory($exactBody)===true,'detector: exactly 65536-byte body in scope');
$out=Access::rewriteCategoryBody(['method'=>'POST','body'=>$exactBody],$indexUrl,$catMap);
ck(json_decode($out['body'],true)['category']===['Ropa Deportiva'],'rewrite: exactly 65536-byte body rewritten');

// Unmapped numeric id preserved, mapped siblings rewritten.
$args=['method'=>'POST','body'=>'{"category":["1248","9999",1247],"pageSize":10}'];
$out=Access::rewriteCategoryBody($args,$indexUrl,$catMap);
ck(json_decode($out['body'],true)===['category'=>['Ropa Deportiva','9999','Bisutería'],'pageSize'=>10],
   'rewrite: unmapped id preserved, others mapped');
// Unchanged category (no id resolvable) preserves original bytes exactly.
$args=['method'=>'POST','body'=>'{"category": ["9999"], "pageSize": 10}'];
ck(Access::rewriteCategoryBody($args,$indexUrl,$catMap)===$args,'rewrite: unresolved category byte-identical');

// --- harden_args integration: detector gates map resolution. ---
// Name-only POST: hardened, body byte-identical, and no map resolution
// is attempted (no transient writes at all).
$GLOBALS['transients']=[];
$GLOBALS['transient_sets']=[];
$nameBody='{"category":["Bisutería"], "pageSize":10}';
$out=Access::harden_args(['method'=>'POST','sslverify'=>false,'redirection'=>5,'body'=>$nameBody],$indexUrl);
ck($out['sslverify']===true && $out['redirection']===0 && $out['body']===$nameBody
   && $GLOBALS['transient_sets']===[] && $GLOBALS['transients']===[],
   'harden_args: name-only untouched, no map resolution');

// Numeric POST with no map available (no vendor/token/remote stubs):
// categoryMapForPayload() resolves to null safely (only a diag write),
// body stays byte-identical apart from the TLS/redirection hardening.
$GLOBALS['transients']=[];
$GLOBALS['transient_sets']=[];
$numericBodySpaced='{"category":["1248"], "pageSize":10}';
$out=Access::harden_args(['method'=>'POST','sslverify'=>false,'redirection'=>5,'body'=>$numericBodySpaced],$indexUrl);
ck($out['sslverify']===true && $out['redirection']===0 && $out['body']===$numericBodySpaced,
   'harden_args: no map available fail-visible, body untouched');
ck(count($GLOBALS['transient_sets'])===1 && $GLOBALS['transient_sets'][0][0]==='bakata_dropi_category_diag_v1'
   && !isset($GLOBALS['transients']['bakata_dropi_category_names_v1']),
   'harden_args: no-map resolution writes diag only, never a map');

// Numeric POST with a cached transient map: rewritten through the real
// categoryMapForPayload() seam, other args hardened but not altered.
$GLOBALS['transients']=['bakata_dropi_category_names_v1'=>['1248'=>'Ropa Deportiva']];
$GLOBALS['transient_sets']=[];
$out=Access::harden_args(['method'=>'POST','sslverify'=>false,'redirection'=>5,'headers'=>['X-Test'=>'1'],'body'=>$numericBodySpaced],$indexUrl);
ck($out['sslverify']===true && $out['redirection']===0 && $out['headers']===['X-Test'=>'1']
   && json_decode($out['body'],true)===['category'=>['Ropa Deportiva'],'pageSize'=>10],
   'harden_args: cached map rewrites numeric category');
ck($GLOBALS['transient_sets']===[], 'harden_args: transient hit needs no provider resolution');
$GLOBALS['transients']=[];
$GLOBALS['transient_sets']=[];

echo "Provider HTTP access guard PASS\n";
