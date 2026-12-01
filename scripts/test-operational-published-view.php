<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/AdminCharts.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CommercialCenterSnapshot.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/OperationalCenterSnapshot.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/OperationalPublishedView.php';
final class TestAdminPanelStub { public const CAPABILITY='manage_options'; }
class_alias(TestAdminPanelStub::class,'Bakata\Core\Intelligence\AdminPanel');
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/OperationalCenterPanel.php';
use Bakata\Core\Intelligence\OperationalPublishedView as V;
use Bakata\Core\Intelligence\OperationalCenterPanel as P;
final class TestWpDie extends RuntimeException
{
    public function __construct(public int $status) { parent::__construct('wp_die'); }
}
function current_user_can(string $capability): bool { return true; }
function check_admin_referer(string $action,string $queryArg): bool { return true; }
function wp_die(string $message='',string $title='',array $args=[]): never {
    throw new TestWpDie((int)($args['response']??0));
}
function esc_html(string $value): string { return htmlspecialchars($value,ENT_QUOTES|ENT_SUBSTITUTE,'UTF-8'); }
function get_transient(string $key): mixed {
    $GLOBALS['bk_transient_reads']=($GLOBALS['bk_transient_reads']??0)+1;
    return $GLOBALS['bk_fallback_snapshot']??false;
}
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

// In opt-in automatic mode there is no fallback to a stale per-user upload.
putenv('BAKATA_OPERATIONAL_AUTO=1');
$GLOBALS['bk_fallback_snapshot']=$raw;
$GLOBALS['bk_transient_reads']=0;
$_SERVER['REQUEST_METHOD']='POST';
foreach (['upload','clear'] as $operation) {
    try { call_user_func([P::class,$operation]); }
    catch (TestWpDie $e) { ck($e->status===409); continue; }
    throw new RuntimeException('Automatic mode accepted a manual operation.');
}
$_GET=[];
ob_start();
P::render();
$html=ob_get_clean();
ck(is_string($html)&&str_contains($html,'Sin publicación automática disponible'));
ck(!str_contains($html,'bk_operational_load')&&!str_contains($html,'bk_operational_clear'));
ck($GLOBALS['bk_transient_reads']===0);
putenv('BAKATA_OPERATIONAL_AUTO');
echo "Published view freshness and safety checks passed.\n";
