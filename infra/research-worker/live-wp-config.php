<?php
declare(strict_types=1);
// Dedicated image only; no connection to the production database.
if (PHP_SAPI!=='cli' || getenv('BAKATA_RESEARCH_LIVE_PILOT')!=='1'
    || getenv('BAKATA_RESEARCH_FIXTURE')!==false || getenv('BAKATA_DROPIFY_SANDBOX')!==false) exit(1);
$path='/run/bakata-private/db-password';
if (!is_file($path) || is_link($path) || filesize($path)!==64) exit(1);
$password=file_get_contents($path);
if (!is_string($password) || !preg_match('/\A[0-9a-f]{64}\z/D',$password)) exit(1);
define('DB_NAME','research'); define('DB_USER','research');
define('DB_PASSWORD',$password); unset($password);
define('DB_HOST','127.0.0.1:3306');
define('DB_CHARSET','utf8mb4'); define('DB_COLLATE','');
$table_prefix='wp_';
define('WP_HOME','https://research.invalid'); define('WP_SITEURL','https://research.invalid');
define('WP_ENVIRONMENT_TYPE','staging');
define('BAKATA_RESEARCH_LIVE_PILOT',true);
define('DISABLE_WP_CRON',true); define('DISALLOW_FILE_MODS',true);
define('DISALLOW_FILE_EDIT',true); define('AUTOMATIC_UPDATER_DISABLED',true);
define('WP_HTTP_BLOCK_EXTERNAL',true); define('WP_ACCESSIBLE_HOSTS','api.dropi.co');
define('WP_DEBUG',false); define('WP_DEBUG_DISPLAY',false); define('WP_DEBUG_LOG',false);
foreach (['AUTH_KEY','SECURE_AUTH_KEY','LOGGED_IN_KEY','NONCE_KEY','AUTH_SALT','SECURE_AUTH_SALT','LOGGED_IN_SALT','NONCE_SALT'] as $key) define($key,bin2hex(random_bytes(32)));
if (getenv('BAKATA_LIVE_PAGE_MODE')==='1') {
    $run=getenv('BAKATA_PILOT_RUN');$store=getenv('BAKATA_PILOT_STORE');
    $last=getenv('BAKATA_PILOT_LAST');$until=getenv('BAKATA_PILOT_UNTIL');
    $first=getenv('BAKATA_PILOT_FIRST');
    // Legacy pilot images/launchers had an implicit first page of one.
    if ($first===false && preg_match('/\A[1-3]\z/D',$last?:'')) $first='1';
    if (!preg_match('/\Apilot-[A-Za-z0-9_-]{1,58}\z/D',$run?:'')
        || !preg_match('/\A[1-9][0-9]{0,9}\z/D',$store?:'')
        || !preg_match('/\A[1-9][0-9]{0,3}\z/D',$last?:'')
        || !preg_match('/\A[1-9][0-9]{0,3}\z/D',$first?:'')
        || (int)$first>(int)$last || (int)$last>2000 || (int)$last-(int)$first>=10
        || !preg_match('/\A[0-9]{10}\z/D',$until?:'')
        || (int)$until<=time() || (int)$until>time()+1800) exit(1);
    define('BAKATA_DROPIFY_BATCH_ENABLED',true);
    define('BAKATA_DROPIFY_BATCH_HOST','research.invalid');
    define('BAKATA_DROPIFY_BATCH_RUN',$run);
    define('BAKATA_DROPIFY_BATCH_STORE',$store);
    define('BAKATA_DROPIFY_BATCH_FIRST',(int)$first);
    define('BAKATA_DROPIFY_BATCH_LAST',(int)$last);
    define('BAKATA_DROPIFY_BATCH_UNTIL',(int)$until);
}
if (!defined('ABSPATH')) define('ABSPATH',__DIR__.'/');
require_once ABSPATH.'wp-settings.php';
