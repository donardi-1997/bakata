<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/DropiCredentialPanel.php';
use Bakata\Core\Intelligence\DropiCredentialPanel as P;
function check(bool $ok): void { if (!$ok) throw new RuntimeException('Credential panel contract failed'); }
function rejects(callable $f): void {
    try {$f();}catch (Throwable){return;}
    throw new RuntimeException('Expected rejection');
}
check(P::validStore('bakata.store') && P::validStore('Bakata Store') && !P::validStore('../other') && !P::validStore(7));
check(P::validToken('a!') && !P::validToken("a\nb") && !P::validToken('a b'));
check(!P::validToken(str_repeat('a',1001)));
$status=P::request('status','bakata.store');
check(array_keys($status)===['schema','op','store_name']);
$save=P::request('save','bakata.store','synthetic-only-token',true);
check($save['replace']===true && preg_match('/^[a-f0-9]{32}$/D',$save['request_id'])===1);
rejects(fn()=>P::request('status','bakata.store','token'));
rejects(fn()=>P::request('save','bakata.store',''));
check(P::response('{"schema":"bakata-dropi-credential-response-v1","status":"configured"}')==='configured');
rejects(fn()=>P::response('{"schema":"bakata-dropi-credential-response-v1","status":"configured","token":"forbidden"}'));
rejects(fn()=>P::response('{"schema":"bakata-dropi-credential-response-v1","status":"connected"}'));
check(P::safePhpSettings('1','') && P::safePhpSettings('On','Off'));
check(!P::safePhpSettings('0','') && !P::safePhpSettings('1','1'));
check(!P::safePhpSettings('1','stderr') && !P::safePhpSettings('',''));
echo "Dropi credential panel offline contracts passed.\n";
