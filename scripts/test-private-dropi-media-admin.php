<?php
// Synthetic checks for bakata-private-dropi-media-admin.php (no WordPress needed).
define('ABSPATH', '/synthetic/');
$GLOBALS['hooks'] = []; $GLOBALS['caps'] = []; $GLOBALS['out'] = []; $GLOBALS['upload_error'] = false;
function add_action($tag, $fn, $priority = 10) { $GLOBALS['hooks'][$tag] = $fn; }
function add_filter($tag, $fn, $priority = 10) { throw new RuntimeException("Server output must not be filtered: $tag"); }
function current_user_can($cap) { return in_array($cap, $GLOBALS['caps'], true); }
function wp_get_upload_dir() { return ['baseurl' => 'https://bakata.store/wp-content/uploads', 'error' => $GLOBALS['upload_error']]; }
function trailingslashit($s) { return rtrim($s, '/') . '/'; }
function admin_url($p) { return 'https://bakata.store/wp-admin/' . $p; }
function plugins_url($p, $file) { return 'https://bakata.store/wp-content/plugins/' . basename(dirname($file)) . '/' . $p; }
function wp_json_encode($v) { return json_encode($v); }
function wp_enqueue_script($h, $src, $deps, $ver, $footer) { $GLOBALS['out'][] = [$h, $src, $footer]; }
function wp_add_inline_script($h, $code, $position) { $GLOBALS['out'][] = [$h, $code, $position]; }
require __DIR__ . '/../wp-content/plugins/bakata-core/src/Commerce/bakata-private-dropi-media-admin.php';
function check($ok, $msg) { if (!$ok) { throw new RuntimeException($msg); } }
check(array_keys($GLOBALS['hooks']) === ['admin_enqueue_scripts'], 'Only the admin script hook may be registered');
$run = static function (array $caps, $error = false) { $GLOBALS['caps'] = $caps; $GLOBALS['upload_error'] = $error; $GLOBALS['out'] = []; ($GLOBALS['hooks']['admin_enqueue_scripts'])('edit.php'); return $GLOBALS['out']; };
foreach ([[], ['manage_options'], ['manage_woocommerce']] as $caps) { check($run($caps) === [], 'Script needs both capabilities'); }
check($run(['manage_options', 'manage_woocommerce'], 'closed') === [], 'No script without an upload directory');
$out = $run(['manage_options', 'manage_woocommerce']);
check($out[0] === ['bakata-private-dropi-media', 'https://bakata.store/wp-content/plugins/bakata-core/assets/js/private-dropi-media.js', true], 'Unexpected script');
$config = json_decode(substr($out[1][1], strlen('window.bakataPrivateDropiMedia='), -1), true);
check($out[1][2] === 'before' && $config === ['uploads' => 'https://bakata.store/wp-content/uploads/bakata-dropi/', 'handler' => 'https://bakata.store/wp-admin/index.php'], 'Unexpected configuration');
echo "PRIVATE_MEDIA_ADMIN_PASS\n";
