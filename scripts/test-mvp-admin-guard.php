<?php
// Isolated policy fixtures; never load WordPress or contact a provider.
define('ABSPATH', '/synthetic/');
class WP_Error {
    public function __construct(public $code, public $message, public $data) {}
}
class FixtureDenied extends RuntimeException {}
$GLOBALS['fixture_admin']=true;
$GLOBALS['fixture_cap']=false;
$GLOBALS['fixture_logged_in']=false;
$GLOBALS['fixture_ajax']=true;
$GLOBALS['pagenow']='admin-ajax.php';
function add_action(...$args) {}
function add_filter(...$args) {}
function is_admin(){return $GLOBALS['fixture_admin'];}
function current_user_can($cap){return $cap==='manage_options' && $GLOBALS['fixture_cap'];}
function is_user_logged_in(){return $GLOBALS['fixture_logged_in'];}
function wp_doing_ajax(){return $GLOBALS['fixture_ajax'];}
function wp_die($message,$title,$args){throw new FixtureDenied((string)$args['response']);}
function auth_redirect(){throw new FixtureDenied('redirect');}
function is_wp_error($result){return $result instanceof WP_Error;}
function check($ok){if(!$ok)throw new RuntimeException('fixture assertion failed');}
require __DIR__.'/../infra/nginx/prelaunch/bakata-mvp-admin-guard.php';
function denied($expected){
    try { bakata_mvp_admin_guard(); }
    catch(FixtureDenied $e){check($e->getMessage()===$expected);return;}
    throw new RuntimeException('unexpected authorization');
}
denied('403');
$GLOBALS['fixture_ajax']=false;
foreach(['admin-post.php','async-upload.php'] as $page){
    $GLOBALS['pagenow']=$page;denied('403');
}
$GLOBALS['pagenow']='index.php';denied('redirect');
$GLOBALS['fixture_logged_in']=true;denied('403');
$GLOBALS['fixture_cap']=true;bakata_mvp_admin_guard();
check(bakata_mvp_rest_guard(null)===null);
$err=new WP_Error('rest_cookie_invalid_nonce','synthetic',['status'=>403]);
check(bakata_mvp_rest_guard($err)===$err);
$GLOBALS['fixture_cap']=false;
check(bakata_mvp_rest_guard(null) instanceof WP_Error);
$GLOBALS['fixture_logged_in']=false;
check(bakata_mvp_rest_guard(true) instanceof WP_Error);
$GLOBALS['fixture_admin']=false;bakata_mvp_admin_guard();
echo "MVP_ADMIN_GUARD_FIXTURES_PASS\n";
