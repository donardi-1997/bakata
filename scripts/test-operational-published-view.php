<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CommercialCenterSnapshot.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/OperationalCenterSnapshot.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/OperationalPublishedView.php';
use Bakata\Core\Intelligence\OperationalPublishedView as V;
function ck(bool $v): void { if (!$v) throw new RuntimeException('Published view assertion failed.'); }
$raw=stream_get_contents(STDIN,262145);
$d=json_decode($raw,true,16,JSON_THROW_ON_ERROR);
$now=strtotime($d['as_of'].'T12:00:00Z');
$path=tempnam(sys_get_temp_dir(),'bk-view-');
$symlink=$path.'-symlink';
$hardlink=$path.'-hardlink';
try {
    file_put_contents($path,$raw); chmod($path,0640); touch($path,$now);
    ck(V::read($path,$now)['status']==='fresh');
    ck(V::read($path,$now)['data']['revision']===$d['revision']);
    if (function_exists('symlink') && @symlink($path,$symlink)) {
        ck(V::read($symlink,$now)['status']==='invalid');
        unlink($symlink);
    }
    if (function_exists('link') && @link($path,$hardlink)) {
        ck(V::read($path,$now)['status']==='invalid');
        unlink($hardlink);
    }
    ck(V::read($path,$now+901)['status']==='stale');
    ck(V::read($path,$now-1)['status']==='invalid');
    touch($path,strtotime($d['as_of'].'T23:59:59Z'));
    ck(V::read($path,strtotime($d['as_of'].'T23:59:59Z')+2)['status']==='stale');
    touch($path,$now); chmod($path,0660);
    ck(V::read($path,$now)['status']==='invalid');
    chmod($path,0640); file_put_contents($path,'invalid'); touch($path,$now);
    ck(V::read($path,$now)['status']==='invalid');
    unlink($path);
    ck(V::read($path,$now)['status']==='missing');
} finally {
    if (file_exists($symlink)||is_link($symlink)) unlink($symlink);
    if (file_exists($hardlink)) unlink($hardlink);
    if (file_exists($path)) unlink($path);
}
echo "Published view freshness and safety checks passed.\n";
