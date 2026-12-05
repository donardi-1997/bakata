<?php
declare(strict_types=1);

use Bakata\Core\Webhooks\EventScope;
use Bakata\Core\Webhooks\ReceiptResult as R;
use Bakata\Core\Webhooks\WpReceiptLedger;
use Bakata\Core\Webhooks\WebhookInbox;
use Bakata\Core\Payments\MercadoPagoWebhookReceipt;

require_once WP_PLUGIN_DIR . '/bakata-core/src/Payments/MercadoPagoWebhookSignature.php';
require_once WP_PLUGIN_DIR . '/bakata-core/src/Payments/MercadoPagoWebhookReceipt.php';

if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES') !== '1'
    || !in_array(wp_parse_url(home_url(),PHP_URL_HOST),['localhost','127.0.0.1'],true)
    || !class_exists(WpReceiptLedger::class)) {
    throw new RuntimeException('Refusing ledger fixtures outside isolated CI.');
}
$GLOBALS['bakata_receipt_checks']=0;
function receipt_check(bool $condition,string $label): void {
    if (!$condition) { throw new RuntimeException('Failed: '.$label); }
    $GLOBALS['bakata_receipt_checks']++;
}
function receipt_reject(callable $fn,string $message): void {
    try { $fn(); } catch (RuntimeException $e) {
        receipt_check(str_contains($e->getMessage(),$message),$message); return;
    }
    throw new RuntimeException('Expected rejection: '.$message);
}
global $wpdb;
$admins=get_users(['role'=>'administrator','number'=>1,'fields'=>'ID']);
if (!$admins) { throw new RuntimeException('CI administrator missing.'); }
$previous=get_current_user_id();
$now=new DateTimeImmutable('now');
$key=hash('sha256','ci-receipt');
$fp=hash('sha256','original');
try {
    $ledger=new WpReceiptLedger($wpdb);
    wp_set_current_user(0);
    receipt_reject(fn()=>$ledger->install(),'administrator capability');
    wp_set_current_user((int)$admins[0]);
    $ledger->install();
    $ledger->install();
    receipt_check(!$ledger->matches($key,$fp),'new receipt absent');
    receipt_check($ledger->claim($key,$fp,$now)===R::Recorded,'first receipt recorded');
    $second=new WpReceiptLedger($wpdb);
    receipt_check($second->claim($key,$fp,$now)===R::Duplicate,'durable duplicate across instances');
    receipt_reject(fn()=>$second->claim($key,hash('sha256','changed'),$now),'identity conflict');
    receipt_check($second->matches($key,$fp),'original fingerprint retained');
    receipt_check(!$second->matches($key,hash('sha256','changed')),'conflict not stored');
    $scope=new EventScope('ci-store','ci-supplier','ci-account');
    $group=['supplierId'=>'ci-supplier','operationReference'=>hash('sha256','operation'),'contentFingerprint'=>hash('sha256','content')];
    $inbox=new WebhookInbox($ledger);
    receipt_check($inbox->registerPreview($scope,$group,$now)===R::Recorded,'binding recorded');
    $body=json_encode([
        'operationReference'=>$group['operationReference'],'contentFingerprint'=>$group['contentFingerprint'],
        'eventId'=>'ci-event','state'=>'shipped','occurredAt'=>gmdate('Y-m-d\TH:i:s\Z',$now->getTimestamp()),
        'carrier'=>'ci-carrier','trackingNumber'=>'CI-SYNTHETIC-TRACKING',
    ],JSON_THROW_ON_ERROR);
    $secret=random_bytes(32);
    $ts=(string)$now->getTimestamp();
    $sig='v1='.hash_hmac('sha256',json_encode(['bakata-webhook-v1',...$scope->values(),'ci-key',$ts,hash('sha256',$body)],JSON_THROW_ON_ERROR),$secret);
    receipt_check($inbox->receive($scope,'ci-key',$secret,$ts,$sig,$body,$now,300)===R::Recorded,'signed receipt stored');
    receipt_check((new WebhookInbox($second))->receive($scope,'ci-key',$secret,$ts,$sig,$body,$now,300)===R::Duplicate,'signed replay persisted');
    $mpSecret=random_bytes(32);
    $mpNowMilliseconds=((int)$now->format('U'))*1000;
    $mpTimestamp=(string)$mpNowMilliseconds;
    $mpDataId='ci-payment-synthetic';
    $mpRequestId='ci-mp-request';
    $mpManifest='id:'.$mpDataId.';request-id:'.$mpRequestId.';ts:'.$mpTimestamp.';';
    $mpSignature='ts='.$mpTimestamp.',v1='.hash_hmac('sha256',$mpManifest,$mpSecret);
    $mpScope='qa.ci-store.ci-seller';
    $mpReceipt=new MercadoPagoWebhookReceipt($ledger,$mpScope);
    $mpFirst=$mpReceipt->receive($mpSignature,$mpRequestId,$mpDataId,$mpSecret,$mpNowMilliseconds);
    receipt_check($mpFirst['status']==='recorded','Mercado Pago signed receipt recorded in isolated DB');
    $mpSecond=(new MercadoPagoWebhookReceipt($second,$mpScope))
        ->receive($mpSignature,$mpRequestId,$mpDataId,$mpSecret,$mpNowMilliseconds);
    receipt_check($mpSecond['status']==='duplicate','Mercado Pago receipt persists across ledger instances');
    receipt_reject(
        fn()=>$mpReceipt->receive(
            'ts='.$mpTimestamp.',v1='.hash_hmac(
                'sha256',
                'id:ci-payment-rebound;request-id:'.$mpRequestId.';ts:'.$mpTimestamp.';',
                $mpSecret
            ),
            $mpRequestId,'ci-payment-rebound',$mpSecret,$mpNowMilliseconds
        ),
        'identity conflict'
    );
    $table=$wpdb->prefix.'bakata_receipts_v1';
    $rows=$wpdb->get_results("SELECT * FROM {$table}",ARRAY_A);
    receipt_check(count($rows)===4,'four unique durable records');
    $serializedRows=json_encode($rows,JSON_THROW_ON_ERROR);
    receipt_check(!str_contains($serializedRows,'CI-SYNTHETIC-TRACKING'),'no raw guide or payload');
    receipt_check(!str_contains($serializedRows,$mpSecret),'no raw Mercado Pago secret');
    receipt_check(!str_contains($serializedRows,$mpDataId) && !str_contains($serializedRows,$mpRequestId),'no raw provider identifiers');
} finally { wp_set_current_user($previous); }
$checks=$GLOBALS['bakata_receipt_checks'];
if ($checks!==17) { throw new RuntimeException('Unexpected ledger check count: '.$checks); }
echo "Webhook durable receipts: {$checks} checks passed.\n";
