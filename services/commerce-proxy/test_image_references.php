<?php
require dirname(__DIR__,2).'/wp-content/plugins/bakata-core/src/Commerce/DropifyDraftImport.php';
use Bakata\Core\Commerce\DropifyDraftImport;
$x=(object)['gallery'=>[(object)['urlS3'=>'catalog/image one.jpg'],(object)['urlS3'=>'https://evil.invalid/x.jpg'],(object)['urlS3'=>'../x.jpg']], 'photos'=>[(object)['urlS3'=>'catalog/image%20one.jpg'],(object)['url'=>'images/real.png'],(object)['url'=>'//evil.invalid/a']]];
$expected=['https://d39ru7awumhhs2.cloudfront.net/catalog/image%20one.jpg','https://api.dropi.co/images/real.png'];
if(DropifyDraftImport::imageReferences($x)!==$expected)throw new RuntimeException('reference mismatch');
echo "IMAGE_REFERENCES_PASS\n";
