<?php
declare(strict_types=1);
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Commerce/DropifyDraftImport.php';
use Bakata\Core\Commerce\DropifyDraftImport;
$m=new ReflectionMethod(DropifyDraftImport::class,'stockObservation');
$cases=[
    [[], 'warehouse_product', ['', 'unknown']],
    [['stock'=>null], 'warehouse_product', ['', 'unknown']],
    [['stock'=>0], 'warehouse_product', ['0','direct']],
    [['stock'=>'51'], 'warehouse_product', ['51','direct']],
    [['stock'=>'51.00'], 'warehouse_product', ['51','direct']],
    [['stock'=>1.5], 'warehouse_product', ['', 'unknown']],
    [['stock'=>true], 'warehouse_product', ['', 'unknown']],
    [['stock'=>'1e3'], 'warehouse_product', ['', 'unknown']],
    [['stock'=>-1], 'warehouse_product', ['', 'unknown']],
    [['stock'=>51,'warehouse_product'=>[]], 'warehouse_product', ['51','direct']],
    [['warehouse_product'=>[(object)['stock'=>20],(object)['stock'=>31]]], 'warehouse_product', ['51','warehouse_sum']],
    [['stock'=>51,'warehouse_product'=>[(object)['stock'=>20],(object)['stock'=>31]]], 'warehouse_product', ['51','warehouse_sum']],
    [['stock'=>0,'warehouse_product'=>[(object)['stock'=>51]]], 'warehouse_product', ['51','warehouse_sum']],
    [['stock'=>51,'warehouse_product'=>[(object)['stock'=>0]]], 'warehouse_product', ['0','warehouse_sum']],
    [['warehouse_product'=>[(object)['stock'=>51],(object)[]]], 'warehouse_product', ['', 'unknown']],
    [['stock'=>51,'warehouse_product'=>[(object)['stock'=>-1]]], 'warehouse_product', ['', 'unknown']],
    [['warehouse_product'=>[(object)['stock'=>1000000000],(object)['stock'=>1]]], 'warehouse_product', ['', 'unknown']],
    [['warehouse_product'=>[(object)['stock'=>20,'warehouse_id'=>1],(object)['stock'=>31,'warehouse_id'=>'1']]], 'warehouse_product', ['', 'unknown']],
    [['warehouse_product'=>[(object)['stock'=>20,'warehouse_id'=>1],(object)['stock'=>31,'warehouse_id'=>2]]], 'warehouse_product', ['51','warehouse_sum']],
    [['warehouse_product'=>['stock'=>51]], 'warehouse_product', ['', 'unknown']],
    [['warehouse_product_variation'=>[(object)['stock'=>4],(object)['stock'=>7]]], 'warehouse_product_variation', ['11','warehouse_sum']],
    [['warehouse_product'=>[(object)['stock'=>51]]], 'warehouse_product_variation', ['', 'unknown']],
];
foreach($cases as $i=>[$source,$field,$expected]){
 if($m->invoke(null,(object)$source,$field)!==$expected)throw new RuntimeException('Stock observation regression '.$i);
}
echo json_encode(['status'=>'PASS','stock_cases'=>count($cases)]).PHP_EOL;
