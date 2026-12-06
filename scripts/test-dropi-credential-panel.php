<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/DropiCredentialPanel.php';
use Bakata\Core\Intelligence\DropiCredentialPanel as P;
function check(bool $ok): void { if (!$ok) throw new RuntimeException('Credential panel contract failed'); }
function rejects(callable $f): void {
    try {$f();}catch (Throwable){return;}
    throw new RuntimeException('Expected rejection');
}
check(P::validStore('7') && !P::validStore('0007') && !P::validStore(7));
check(P::validToken('a!') && !P::validToken("a\nb") && !P::validToken('a b'));
check(!P::validToken(str_repeat('a',1001)));
$status=P::request('status','7');
check(array_keys($status)===['schema','op','store_id']);
$save=P::request('save','7','synthetic-only-token',true);
check($save['replace']===true && preg_match('/^[a-f0-9]{32}$/D',$save['request_id'])===1);
rejects(fn()=>P::request('status','7','token'));
rejects(fn()=>P::request('save','7',''));
check(P::response('{"schema":"bakata-dropi-credential-response-v1","status":"configured"}')==='configured');
rejects(fn()=>P::response('{"schema":"bakata-dropi-credential-response-v1","status":"configured","token":"forbidden"}'));
rejects(fn()=>P::response('{"schema":"bakata-dropi-credential-response-v1","status":"connected"}'));
echo "Dropi credential panel offline contracts passed.\n";
