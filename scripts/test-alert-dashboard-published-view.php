<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence {
    final class AdminPanel { public const CAPABILITY='manage_options'; }
}
namespace {
use Bakata\Core\Intelligence\AlertDashboardPanel as Panel;
use Bakata\Core\Intelligence\AlertDashboardPublishedView as View;
use Bakata\Core\Intelligence\AlertDashboardSnapshot as Snapshot;
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/AdminCharts.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/AlertDashboardSnapshot.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/AlertDashboardPublishedView.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/AlertDashboardPanel.php';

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
    $GLOBALS['bk_alert_transient_reads']=($GLOBALS['bk_alert_transient_reads']??0)+1;
    return $GLOBALS['bk_alert_fallback']??false;
}
function check(bool $ok,string $label): void {
    if (!$ok) { throw new RuntimeException('Alert published-view assertion failed: '.$label); }
}
function encode(array $d): string {
    return json_encode($d,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_LINE_TERMINATORS);
}

$raw=stream_get_contents(STDIN,Snapshot::MAX_BYTES+1);
$now=time();
$data=Snapshot::decode($raw,$now);
$path=tempnam(sys_get_temp_dir(),'bk-alert-view-');
$link=$path.'-link';
$hardlink=$path.'-hardlink';
try {
    file_put_contents($path,$raw);
    chmod($path,0640);
    touch($path,$now);
    $view=View::read($path,$now);
    check($view['status']==='fresh'&&$view['data']['archive_ref']===$data['archive_ref'],'fresh');
    check(View::read($path,$now+View::MAX_AGE+1)['status']==='stale','stale mtime');
    check(View::read($path,$now-1)['status']==='invalid','future mtime');
    // Touching an old export must not make it look current.
    $later=strtotime($data['exported_at'])+View::MAX_AGE+60;
    touch($path,$later-10);
    check(View::read($path,$later)['status']==='stale','old export with recent mtime');
    touch($path,$now);
    // A partial page remains readable; coverage is declared by next_after.
    if ($data['rows']!==[]) {
        $partial=$data; $partial['next_after']=max(array_column($data['rows'],'signal_id'));
        file_put_contents($path,encode($partial));
        touch($path,$now);
        $p=View::read($path,$now);
        check($p['status']==='fresh'&&$p['data']['next_after']!==null,'partial page');
    }
    file_put_contents($path,$raw);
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
    file_put_contents($path,str_replace('"delivery_enabled":false','"delivery_enabled":true',$raw));
    touch($path,$now);
    check(View::read($path,$now)['status']==='invalid','delivery tamper');
    unlink($path);
    check(View::read($path,$now)['status']==='missing','missing');
} finally {
    if (file_exists($link)||is_link($link)) { unlink($link); }
    if (file_exists($hardlink)) { unlink($hardlink); }
    if (file_exists($path)) { unlink($path); }
}

putenv('BAKATA_ALERT_DASHBOARD_AUTO=1');
$GLOBALS['bk_alert_fallback']=$raw;
$GLOBALS['bk_alert_transient_reads']=0;
$_SERVER['REQUEST_METHOD']='POST';
foreach (['upload','clear'] as $operation) {
    try { call_user_func([Panel::class,$operation]); }
    catch (TestWpDie $e) { check($e->status===409,$operation.' status'); continue; }
    throw new RuntimeException('Automatic alert mode accepted a manual source operation.');
}
$_GET=[];
ob_start();
Panel::render();
$html=ob_get_clean();
check(is_string($html)&&str_contains($html,'Sin proyección local disponible.'),'auto status');
check(!str_contains($html,'type="file"')&&!str_contains($html,'bakata_alert'),'no upload form');
check($GLOBALS['bk_alert_transient_reads']===0,'no transient reads');
putenv('BAKATA_ALERT_DASHBOARD_AUTO');
echo "Alert dashboard published-view checks passed.\n";
}
