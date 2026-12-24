<?php
// The release bootstrap loads both files, in order, only while the prelaunch guard exists.
$file = __DIR__ . '/../wp-content/plugins/bakata-core/bakata-core.php';
$source = str_replace("\r\n", "\n", (string) file_get_contents($file));
$block = "if (\\function_exists('bakata_mvp_admin_guard')) {\n"
    . "    require_once __DIR__ . '/src/Commerce/bakata-private-dropi-media.php';\n"
    . "    require_once __DIR__ . '/src/Commerce/bakata-private-dropi-media-admin.php';\n}\n";
if (substr_count($source, $block) !== 1 || substr_count($source, 'bakata-private-dropi-media') !== 2) {
    throw new RuntimeException('Private media must load only behind the prelaunch guard');
}
define('ABSPATH', '/synthetic/');
$GLOBALS['hooks'] = [];
function add_action($tag, $fn, $priority = 10) { $GLOBALS['hooks'][] = "$tag:$priority"; }
function add_filter($tag, $fn, $priority = 10) { $GLOBALS['hooks'][] = "$tag:$priority"; }
$run = str_replace('__DIR__', var_export(dirname($file), true), $block);
eval($run);
if ($GLOBALS['hooks'] !== []) { throw new RuntimeException('Loaded without the prelaunch guard'); }
eval('function bakata_mvp_admin_guard() {}');
eval($run);
$want = ['init:20', 'admin_enqueue_scripts:10'];
if ($GLOBALS['hooks'] !== $want) { throw new RuntimeException('Unexpected hooks: ' . implode(',', $GLOBALS['hooks'])); }
echo "PRIVATE_MEDIA_LOADER_PASS\n";
