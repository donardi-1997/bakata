<?php
declare(strict_types=1);
// Live-only application HTTP gate for a future isolated CLI image.
// Never load on the storefront, in fixture images, or as a public plugin.
// The caller must first establish independent network isolation and an
// authoritative durable page reservation. This is not that boundary.
require_once __DIR__.'/catalog-egress-policy.php';

final class BakataLiveCatalogHttpGate
{
    private ?array $scope = null;
    private ?string $token = null;
    private ?Closure $verify = null;
    private bool $installed = false;
    private bool $closed = false;
    private int $admitted = 0;

    public function __debugInfo(): array
    {
        return ['installed'=>$this->installed,'closed'=>$this->closed,'admitted'=>$this->admitted];
    }

    public function __serialize(): array
    {
        throw new RuntimeException('Live gate cannot be serialized.');
    }

    private static function isolated(): bool
    {
        return PHP_SAPI === 'cli' && defined('WP_CLI') && WP_CLI === true
            && defined('BAKATA_RESEARCH_LIVE_PILOT') && BAKATA_RESEARCH_LIVE_PILOT === true
            && getenv('BAKATA_RESEARCH_FIXTURE') !== '1'
            && getenv('BAKATA_DROPIFY_SANDBOX') !== '1'
            && wp_get_environment_type() === 'staging'
            && defined('DISABLE_WP_CRON') && DISABLE_WP_CRON === true
            && defined('DISALLOW_FILE_MODS') && DISALLOW_FILE_MODS === true
            && defined('WP_HTTP_BLOCK_EXTERNAL') && WP_HTTP_BLOCK_EXTERNAL === true
            && defined('WP_ACCESSIBLE_HOSTS') && WP_ACCESSIBLE_HOSTS === 'api.dropi.co';
    }

    public function install(): void
    {
        if ($this->installed || $this->closed || !self::isolated()) {
            throw new RuntimeException('Isolated live HTTP gate required.');
        }
        // Install while unarmed, before any supplier-facing code runs.
        add_filter('pre_http_request',[$this,'filter'],PHP_INT_MAX,3);
        $this->installed = true;
    }

    public function arm(array $scope, string $token, Closure $verify): void
    {
        if (!$this->installed || $this->closed || $this->scope !== null
            || !self::isolated()
            || home_url() !== 'https://research.invalid'
            || site_url() !== 'https://research.invalid'
            || !current_user_can('manage_options')
            || !function_exists('bakata_catalog_batch_scope')
            || !function_exists('bakata_catalog_batch_approval')
            || !defined('BAKATA_DROPIFY_BATCH_FIRST') || !is_int(BAKATA_DROPIFY_BATCH_FIRST)
            || BAKATA_DROPIFY_BATCH_FIRST < 1
            || !defined('BAKATA_DROPIFY_BATCH_LAST')
            || !is_int(BAKATA_DROPIFY_BATCH_LAST)
            || BAKATA_DROPIFY_BATCH_LAST < BAKATA_DROPIFY_BATCH_FIRST || BAKATA_DROPIFY_BATCH_LAST > 2000
            || BAKATA_DROPIFY_BATCH_LAST - BAKATA_DROPIFY_BATCH_FIRST >= 10
            || !defined('BAKATA_DROPIFY_BATCH_UNTIL')
            || count($scope) !== 5
            || array_diff(array_keys($scope),['run','store','page','until','attempt'])
            || !is_string($scope['run']??null)
            || !preg_match('/\Apilot-[A-Za-z0-9_-]{1,58}\z/D',$scope['run'])
            || !is_string($scope['store']??null)
            || !preg_match('/\A[1-9][0-9]{0,9}\z/D',$scope['store'])
            || !is_int($scope['page']??null) || $scope['page'] < BAKATA_DROPIFY_BATCH_FIRST
            || $scope['page'] > BAKATA_DROPIFY_BATCH_LAST
            || !is_int($scope['until']??null) || $scope['until'] !== BAKATA_DROPIFY_BATCH_UNTIL
            || $scope['until'] <= time() || $scope['until'] > time()+1800
            || !is_string($scope['attempt']??null)
            || !preg_match('/\A[0-9a-f]{32}\z/D',$scope['attempt'])
            || !preg_match('/\A[!-~]{1,1000}\z/D',$token)
            || !bakata_catalog_batch_scope($scope['run'],$scope['store'],$scope['page'])) {
            $this->closed = true;
            throw new RuntimeException('Live catalog scope denied.');
        }
        // This callback must perform a strong, authoritative read of the
        // existing durable coordinator reservation. It must not call Dropi
        // or create a new authorization. Check again at the HTTP boundary.
        try {
            $verified = $verify($scope) === true;
        } catch (Throwable $e) {
            $verified = false;
        }
        if (!$verified) {
            $this->closed = true;
            throw new RuntimeException('Live reservation not verified.');
        }
        $this->scope = $scope;
        $this->token = $token;
        $this->verify = $verify;
    }

    private function deny(): WP_Error
    {
        return new WP_Error('bk_live_catalog_denied','Catalog request denied.');
    }

    private static function connectorReceipt(array $scope): bool
    {
        global $wpdb;
        if (!isset($wpdb) || !is_object($wpdb)
            || !is_string($wpdb->options??null)
            || !preg_match('/\A[A-Za-z0-9_]+\z/D',$wpdb->options)) {
            return false;
        }
        $approval=bakata_catalog_batch_approval($scope['run'],$scope['page']);
        if (!defined('BAKATA_DROPIFY_CATALOG_APPROVAL_REF')
            || BAKATA_DROPIFY_CATALOG_APPROVAL_REF !== $approval
            || !defined('BAKATA_DROPIFY_CATALOG_READ') || BAKATA_DROPIFY_CATALOG_READ !== true
            || !defined('BAKATA_DROPIFY_CATALOG_APPROVED_UNTIL') || BAKATA_DROPIFY_CATALOG_APPROVED_UNTIL !== $scope['until']
            || !defined('BAKATA_DROPIFY_CATALOG_APPROVED_STORE') || BAKATA_DROPIFY_CATALOG_APPROVED_STORE !== $scope['store']
            || !defined('BAKATA_DROPIFY_CATALOG_APPROVED_OFFSET') || BAKATA_DROPIFY_CATALOG_APPROVED_OFFSET !== ($scope['page']-1)*10
            || !defined('BAKATA_DROPIFY_CATALOG_APPROVED_QUERY') || BAKATA_DROPIFY_CATALOG_APPROVED_QUERY !== '') {
            return false;
        }
        $name='bk_dropify_catalog_'.hash('sha256',$approval);
        $raw=$wpdb->get_var($wpdb->prepare("SELECT option_value FROM ".$wpdb->options." WHERE option_name=%s",$name));
        $record=is_string($raw) && strlen($raw)<=1024 ? json_decode($raw,true) : null;
        return is_array($record) && count($record)===3
            && ($record['store']??null)===$scope['store']
            && ($record['offset']??null)===($scope['page']-1)*10
            && is_string($record['at']??null)
            && ($at=strtotime($record['at']))!==false
            && $at<=time() && time()-$at<=45 && $at<$scope['until'];
    }

    public function filter($pre,$args,$url)
    {
        // Bootstrap is denied without spending the one-page admission.
        if (!$this->installed || $this->closed || $this->scope === null) {
            return $this->deny();
        }
        // Consume before validation: any ambiguous/invalid request after
        // arming closes this process. Never allow a retry or second request.
        $this->closed = true;
        $scope=$this->scope;
        $token=$this->token;
        $verify=$this->verify;
        $this->scope=null;
        $this->token=null;
        $this->verify=null;
        try {
            if ($pre !== false || !self::isolated()
                || home_url() !== 'https://research.invalid'
                || site_url() !== 'https://research.invalid'
                || !current_user_can('manage_options')
                || !bakata_catalog_batch_scope($scope['run'],$scope['store'],$scope['page'])
                || !bakata_research_catalog_request_allowed($url,$args,$scope,$token,time())
                || !self::connectorReceipt($scope)
                || $verify($scope)!==true
                || $scope['until']<=time()) {
                return $this->deny();
            }
            ++$this->admitted;
            // WordPress performs the existing connector's request; no second
            // client, no response body interception, no credential logging.
            return false;
        } catch (Throwable $e) {
            return $this->deny();
        }
    }

    public function admitted(): int { return $this->admitted; }
}
