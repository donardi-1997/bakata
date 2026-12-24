<?php
define('ABSPATH','/synthetic/');
function add_action(...$args){}
require __DIR__.'/../wp-content/plugins/bakata-core/src/Commerce/bakata-private-dropi-media.php';
$h=str_repeat('a',24);
$cases=[
 ['dropi-21-'.$h.'.jpg',21],
 ['dropi-21-'.$h.'-100x100.jpg',21],
 ['dropi-21-'.$h.'-600x598.jpg',21],
 ['dropi-21-'.$h.'-scaled.jpg',21],
 ['dropi-21-'.$h.'-scaled-100x100.jpg',0],
 ['dropi-21-'.$h.'.php',0],
 ['../dropi-21-'.$h.'.jpg',0],
 ['dropi-21-'.$h.'.jpg/extra',0],
 ['dropi-0-'.$h.'.jpg',0],
 ['dropi-21-'.$h.'.jpg?x=1',0],
 ['dropi-21-'.$h.'-0001x100.jpg',0],
 ['dropi-21-'.str_repeat('f',23).'.jpg',0],
];
foreach($cases as [$name,$expected])if(bakata_private_media_product($name)!==$expected)throw new RuntimeException('Private media filename mismatch');
echo "PRIVATE_MEDIA_FILENAME_CASES_PASS ".count($cases).PHP_EOL;
