<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Assist.php';
use Bakata\Core\WhatsApp\AfterSales;

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC after-sales: '.$label);}

$afterSales=new AfterSales();
$now=1700000000;
$paid=['paid'=>true,'status'=>'completed'];

// Warranty: always a human review, with the evidence the operator needs.
$result=$afterSales->classify($paid,0,$now,'El producto llegó roto');
co($result['case']==='warranty'&&$result['handoff']===true&&$result['eligible']===null,'warranty routes to a human');
co($result['reason']==='warranty_requires_human_review'&&in_array('foto o video del defecto',$result['required_evidence'],true),'warranty evidence');
$message=$afterSales->message($result);
co(str_contains($message,'no puedo confirmar')&&!str_contains($message,'$')&&!str_contains($message,'garantizado'),'warranty message makes no promise');

// Return/retracto uses a conservative calendar-day window and never decides alone.
$within=$afterSales->classify($paid,$now-86400,$now,'Quiero devolución');
co($within['eligible']===true&&$within['reason']==='within_retract_window'&&$within['handoff']===true,'within window still needs a human');
$outside=$afterSales->classify($paid,$now-6*86400,$now,'Quiero devolución');
co($outside['eligible']===false&&$outside['reason']==='outside_retract_window','outside window is reported');
co(str_contains($afterSales->message($outside),'excepción'),'outside message mentions human review');

// Missing, future or unpaid facts fail closed.
co($afterSales->classify($paid,0,$now,'Quiero devolución')['reason']==='missing_delivery_date','missing delivery date');
co($afterSales->classify($paid,$now+100,$now,'Quiero devolución')['reason']==='delivery_date_in_future','future delivery date');
co($afterSales->classify(['paid'=>false],$now-100,$now,'Quiero reembolso')['reason']==='refund_review_required','unpaid refund needs review');

// Delivery issue and unknown text.
$delivery=$afterSales->classify($paid,0,$now,'No llegó mi pedido');
co($delivery['case']==='delivery_issue'&&$delivery['reason']==='logistics_review'&&$delivery['handoff']===true,'delivery issue');
$unknown=$afterSales->classify($paid,0,$now,'Hola, quiero comprar');
co($unknown['case']==='unknown'&&$unknown['handoff']===false,'non post-sale text is not escalated');

// No order facts means no data is assumed.
$missing=$afterSales->classify(null,0,$now,'Tengo una garantía');
co($missing['reason']==='order_required'&&$missing['handoff']===true,'order facts are required');

// Every message avoids unauthorized promises and is deterministic.
foreach([$within,$outside,$delivery,$missing,$afterSales->classify($paid,0,$now,'Quiero cambio')] as $case){
    $text=$afterSales->message($case);
    foreach(['garantizado','inmediato','100%','gratis'] as $promise)co(!str_contains(mb_strtolower($text),$promise),'no promise: '.$promise);
}
co($afterSales->classify($paid,$now-86400,$now,'Quiero devolución')===$within,'deterministic');
co($afterSales->classify($paid,$now-86400,$now,str_repeat('a',10000))['case']==='unknown','input is bounded');

echo "BCC after-sales: OK\n";
