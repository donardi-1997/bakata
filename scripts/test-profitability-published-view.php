<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence {
    final class AdminPanel { public const CAPABILITY='manage_options'; }
}
namespace {
use Bakata\Core\Intelligence\CatalogReviewSnapshot as Catalog;
use Bakata\Core\Intelligence\ProfitabilityPanel as Panel;
use Bakata\Core\Intelligence\ProfitabilityPublishedView as View;
use Bakata\Core\Intelligence\ProfitabilitySnapshot as Snapshot;
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/PreviewSnapshot.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CatalogReviewSnapshot.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/ProfitabilitySnapshot.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/ProfitabilityPublishedView.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/ProfitabilityPanel.php';

final class TestWpDie extends RuntimeException
{
    public function __construct(public int $status) { parent::__construct('wp_die'); }
}
function current_user_can(string $capability): bool { return true; }
function check_admin_referer(string $action,string $queryArg): bool { return true; }
function get_current_user_id(): int { return 1; }
function wp_die(string $message='',string $title='',array $args=[]): never {
    throw new TestWpDie((int)($args['response']??0));
}
function esc_html(string $value): string { return htmlspecialchars($value,ENT_QUOTES|ENT_SUBSTITUTE,'UTF-8'); }
function get_transient(string $key): mixed {
    $GLOBALS['bk_profit_transient_reads']=($GLOBALS['bk_profit_transient_reads']??0)+1;
    return $GLOBALS['bk_profit_fallback']??false;
}
function check(bool $ok,string $label): void {
    if (!$ok) { throw new RuntimeException('Profitability published-view assertion failed: '.$label); }
}

$raw=stream_get_contents(STDIN,Snapshot::MAX_BYTES+1);
$now=time();
$data=Snapshot::decode($raw,$now);
$page=Catalog::decode(file_get_contents('/tmp/bakata-catalog-review.json'),$now);
$path=tempnam(sys_get_temp_dir(),'bk-profit-view-');
$link=$path.'-link';
$hardlink=$path.'-hardlink';
try {
    file_put_contents($path,$raw);
    chmod($path,0640);
    touch($path,$now);
    $view=View::read($path,$now);
    check($view['status']==='fresh'&&$view['data']['link']['id']===$data['link']['id'],'fresh');
    check($view['published_at']===$now,'published_at');
    check(View::read($path,$now+View::MAX_AGE+1)['status']==='stale','stale mtime');
    check(View::read($path,$now-1)['status']==='invalid','future mtime');
    // A fresh file whose declared validity has expired must not be shown as ready.
    $expired=strtotime($data['valid_until'])+1;
    touch($path,$expired);
    check(View::read($path,$expired)['status']==='invalid','expired dossier');
    touch($path,$now);
    if (function_exists('symlink')&&@symlink($path,$link)) {
        check(View::read($link,$now)['status']==='invalid','symlink');
        unlink($link);
    }
    if (function_exists('link')&&@link($path,$hardlink)) {
        check(View::read($path,$now)['status']==='invalid','hardlink');
        unlink($hardlink);
    }
    chmod($path,0660);
    check(View::read($path,$now)['status']==='invalid','group writable');
    chmod($path,0640);
    file_put_contents($path,str_replace('"approval_granted":false','"approval_granted":true',$raw));
    touch($path,$now);
    check(View::read($path,$now)['status']==='invalid','approval tamper');
    file_put_contents($path,'invalid');
    touch($path,$now);
    check(View::read($path,$now)['status']==='invalid','garbage');
    unlink($path);
    check(View::read($path,$now)['status']==='missing','missing');
} finally {
    if (file_exists($link)||is_link($link)) { unlink($link); }
    if (file_exists($hardlink)) { unlink($hardlink); }
    if (file_exists($path)) { unlink($path); }
}

// Manual default keeps the transient fallback.
putenv('BAKATA_PROFITABILITY_AUTO');
$GLOBALS['bk_profit_fallback']=$raw;
check(Panel::current($page)!==null,'manual fallback');

// Opt-in auto mode: no transient fallback, manual operations rejected, no file input.
putenv('BAKATA_PROFITABILITY_AUTO=1');
$GLOBALS['bk_profit_transient_reads']=0;
$_SERVER['REQUEST_METHOD']='POST';
foreach (['upload','clear'] as $operation) {
    try { call_user_func([Panel::class,$operation]); }
    catch (TestWpDie $e) { check($e->status===409,$operation.' status'); continue; }
    throw new RuntimeException('Automatic profitability mode accepted a manual source operation.');
}
$_GET=[];
check(Panel::current($page)===null,'auto missing projection');
ob_start();
Panel::form(null);
$html=ob_get_clean();
check(is_string($html)&&str_contains($html,'Sin proyección local disponible.'),'auto status');
check(!str_contains($html,'bakata_profitability_load')&&!str_contains($html,'type="file"'),'no upload form');
check($GLOBALS['bk_profit_transient_reads']===0,'no transient reads');
putenv('BAKATA_PROFITABILITY_AUTO');
echo "Profitability published-view checks passed.\n";
}
