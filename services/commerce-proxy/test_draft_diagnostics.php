<?php
declare(strict_types=1);
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Commerce/DropifyDraftImport.php';
use Bakata\Core\Commerce\DropifyDraftImport;
$m=new ReflectionMethod(DropifyDraftImport::class,'rejectionReason');
$cases=[
 ['Variation SKU missing or invalid','D22'],
 ['Variation SKU equals parent','D23'],
 ['Duplicate provider variation SKU','D24'],
 ['Variation SKU already exists locally','D25'],
 ['Parent SKU missing or invalid','D15'],
 ['Parent SKU already exists locally','D17'],
 ['Unknown selected variation','D29'],
 ['Ambiguous variation attributes','D26'],
 ['Incomplete variation attributes','D30'],
 ['Existing variation mapping denied','D10'],
 ['unreviewed raw secret synthetic','D00'],
];
foreach($cases as [$message,$code]){
 $out=$m->invoke(null,new RuntimeException($message));
 if(!str_contains($out,'('.$code.')')||str_contains($out,'secret synthetic'))throw new RuntimeException('Unsafe diagnostic');
}
if(!str_contains($m->invoke(null,new LogicException('Variation SKU equals parent')),'(D00)'))throw new RuntimeException('Unexpected exception class');
echo "IMPORT_DIAGNOSTICS_PASS ".(count($cases)+1).PHP_EOL;
