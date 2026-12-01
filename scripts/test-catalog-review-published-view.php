<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence {
    final class AdminPanel { public const CAPABILITY='manage_options'; }
}
namespace {
use Bakata\Core\Intelligence\CatalogReviewPanel as Panel;
use Bakata\Core\Intelligence\CatalogReviewPublishedView as View;
use Bakata\Core\Intelligence\CatalogReviewSnapshot as Snapshot;
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/AdminCharts.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CatalogReviewSnapshot.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CatalogReviewPublishedView.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CatalogReviewPanel.php';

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
    $GLOBALS['bk_catalog_transient_reads']=($GLOBALS['bk_catalog_transient_reads']??0)+1;
    return $GLOBALS['bk_catalog_fallback']??false;
}
function check(bool $ok): void {
    if (!$ok) { throw new RuntimeException('Catalog review published-view assertion failed.'); }
}

$raw=stream_get_contents(STDIN,Snapshot::MAX_BYTES+1);
$data=Snapshot::decode($raw,time());
$path=tempnam(sys_get_temp_dir(),'bk-catalog-view-');
$link=$path.'-link';
$hardlink=$path.'-hardlink';
try {
    file_put_contents($path,$raw);
    chmod($path,0640);
    $now=time();
    touch($path,$now);
    $view=View::read($path,$now);
    check($view['status']==='fresh'&&$view['data']['source_page_sha256']===$data['source_page_sha256']);
    check(View::read($path,$now+901)['status']==='stale');
    check(View::read($path,$now-1)['status']==='invalid');
    if (function_exists('symlink')&&@symlink($path,$link)) {
        check(View::read($link,$now)['status']==='invalid');
        unlink($link);
    }
    if (function_exists('link')&&@link($path,$hardlink)) {
        check(View::read($path,$now)['status']==='invalid');
        unlink($hardlink);
    }
    chmod($path,0660);
    check(View::read($path,$now)['status']==='invalid');
    chmod($path,0640);
    file_put_contents($path,'invalid');
    touch($path,$now);
    check(View::read($path,$now)['status']==='invalid');
    unlink($path);
    check(View::read($path,$now)['status']==='missing');
} finally {
    if (file_exists($link)||is_link($link)) { unlink($link); }
    if (file_exists($hardlink)) { unlink($hardlink); }
    if (file_exists($path)) { unlink($path); }
}

// Opt-in auto mode has no stale transient fallback and rejects manual source changes.
putenv('BAKATA_CATALOG_REVIEW_AUTO=1');
$GLOBALS['bk_catalog_fallback']=$raw;
$GLOBALS['bk_catalog_transient_reads']=0;
$_SERVER['REQUEST_METHOD']='POST';
foreach (['upload','clear'] as $operation) {
    try { call_user_func([Panel::class,$operation]); }
    catch (TestWpDie $e) { check($e->status===409); continue; }
    throw new RuntimeException('Automatic catalog mode accepted a manual source operation.');
}
$_GET=[];
ob_start();
Panel::render();
$html=ob_get_clean();
check(is_string($html)&&str_contains($html,'Sin proyección local disponible.'));
check(!str_contains($html,'bakata_catalog_review_load')&&!str_contains($html,'type="file"'));
check($GLOBALS['bk_catalog_transient_reads']===0);
putenv('BAKATA_CATALOG_REVIEW_AUTO');
echo "Catalog review published-view checks passed.\n";
}
