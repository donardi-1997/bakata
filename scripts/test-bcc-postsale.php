<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Commerce.php';
use Bakata\Core\WhatsApp\{AuthorizedLogisticsGateway,OrderGateway,PostSaleStatus};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC postsale: '.$label);}
final class PostSaleFixture implements OrderGateway
{
    public array $order=[];
    public int $writes=0;
    public function get(int $orderId):?array{return $orderId===1?$this->order:null;}
    public function addNote(int $orderId,string $note):bool{$this->writes++;return false;}
    public function requestStatus(int $orderId,string $status):bool{$this->writes++;return false;}
}
$fixture=new PostSaleFixture();
$logistics=new AuthorizedLogisticsGateway($fixture);
foreach(['pending','on-hold','processing','completed','cancelled','refunded','failed','unexpected'] as $status){
    foreach(['','TRACK-FIXTURE'] as $tracking){
        $fixture->order=['status'=>$status,'tracking'=>$tracking,'paid'=>true];
        $result=$logistics->lookup(1);
        co($result['status']==='unknown','Woo status never proves logistics: '.$status);
        co($result['tracking']===($tracking===''?null:$tracking),'tracking preserved as reference only');
        co($result['order_status']===$status,'original Woo status preserved');
    }
}
co($logistics->lookup(2)===null,'unknown order does not invent logistics');
co($fixture->writes===0,'read-only gateway');
co(PostSaleStatus::orderLabel('completed')==='finalizado en el sistema','completed is not delivery');
co(PostSaleStatus::orderLabel('refunded')==='registrado como reembolsado en el sistema','refund status is not a bank receipt');
co(PostSaleStatus::orderLabel('bogus')==='no confirmado','unrecognized status abstains');
co(str_contains(PostSaleStatus::paymentNotice('cod'),'no confirma'),'COD never implies cash collection');
foreach(['mercadopago','bacs',''] as $method){
    co(str_contains(PostSaleStatus::paymentNotice($method),'sin una conciliación verificada'),'no provider confirmation without evidence');
}
echo "BCC postsale: OK\n";
