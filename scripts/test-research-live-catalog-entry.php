<?php
declare(strict_types=1);
// Reproduce WP-CLI eval-file compilation, without a database or HTTP.
define('ABSPATH', __DIR__.'/');
define('WP_CLI', true);
final class WP_CLI {
    public static function error($message): void {
        if ($message !== 'Live catalog page blocked or uncertain; never retry automatically.') {
            throw new LogicException('Unexpected error surface');
        }
        throw new RuntimeException('expected-entry-denial');
    }
}
$root=dirname(__DIR__).'/infra/research-worker/';
$entry=file_get_contents($root.'live-catalog-entry.php');
$implementation=$root.'live-catalog-page.php';
if (!is_string($entry) || !is_file($implementation)
    || substr_count($entry,"require '/opt/bakata/live-catalog-page.php';")!==1
    || !preg_match('/^<\?php\s+declare\(strict_types=1\);/',file_get_contents($implementation))) {
    throw new LogicException('Unexpected entry/implementation contract');
}
// Resolve only the image's fixed path to this checkout for the offline test.
$entry=str_replace("require '/opt/bakata/live-catalog-page.php';",
    'require '.var_export($implementation,true).';',$entry);
$args=[]; // Deliberately invalid invocation; must deny before credentials.
try {
    eval('?>'.$entry);
    throw new LogicException('Invalid page invocation unexpectedly returned');
} catch (RuntimeException $e) {
    if ($e->getMessage()!=='expected-entry-denial') throw $e;
}
echo "WP-CLI eval-file entry compilation, strict required implementation and invalid scope denial PASS.\n";
