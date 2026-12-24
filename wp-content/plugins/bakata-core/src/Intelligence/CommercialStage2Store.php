<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * Persistence and batch evaluation for stage-2 scoring (v1).
 *
 * Own table `{prefix}bakata_stage2_result_v1` (install() is the only DDL
 * path: manage_options-gated, existence-first CREATE TABLE IF NOT EXISTS,
 * then InnoDB / column / index verification that fails closed on an
 * incompatible pre-existing schema; precedent
 * CommercialPrequalificationStore). One row per identity holds the latest
 * stage-2 evaluation of a stage-1 `apto` product: BOS indexes (O/C/R) and
 * gates from OpportunityScore over the full latest catalog population,
 * Pareto layer over aptos only, and per-scenario profitability from
 * CommercialProfitability. The full decoded record (including the BOS
 * row and manifest) is stored in record_payload.
 *
 * Seam design (constructor second argument, interface-array style):
 *   new CommercialStage2Store($wpdbOrNull, [
 *     'latestChunk'     => callable(?string $cursor, int $limit): list<array>,
 *     'aptoRows'        => callable(string $rulesVersion): list<array>,
 *     'loadExisting'    => callable(list<string> $identities): array<string,array>,
 *     'upsert'          => callable(list<array> $dbRows): void,
 *     'deleteStale'     => callable(list<string> $keepIdentities): void,
 *     'checkpointSave'  => callable(array $checkpoint): bool,
 *     'resultRows'      => callable(): list<array>, // aggregates/getResult/listQueue
 *     'config'          => array|callable|null,     // stage-2 config seam
 *     'prequalConfig'   => array|callable|null,     // stage-1 config seam (rules_version)
 *     'now'             => callable(): int,
 *   ])
 * Any seam omitted falls back to the $wpdb production implementation
 * (stage-2 config: loadConfig() ?? defaultConfig(); prequal config:
 * CommercialPrequalification::loadConfig() ?? defaultConfig();
 * now: time()). Tests inject all seams with in-memory fakes and no WP DB.
 * Unknown seam keys are rejected so a typo cannot silently hit production.
 * There is intentionally no checkpointLoad seam: the checkpoint is a
 * completion record only (see below), never read back as a skip gate.
 *
 * Evaluation is single-pass: the full latest catalog population is loaded
 * in keyset chunks and normalized (raw payloads are never retained), the
 * BOS percentile basis is that population, and apto rows join it by
 * identity with observed_at/digest alignment to the stage-1 record.
 * Rows matching an existing result are skipped untouched (see
 * matchesExisting() for the full key, including the BOS indexes whose
 * C1 component depends on the evaluation clock); only changed rows are
 * upserted in chunks (INSERT ... ON DUPLICATE KEY UPDATE with VALUES()
 * syntax). After every upsert of a successful full pass, before the
 * checkpoint is saved, stored rows whose identity is not in the current
 * validated apto item set are pruned (production: complement computed
 * from the stored identity list, then chunked DELETEs of 500; an empty
 * apto set deletes every row). If pruning fails the exception
 * propagates and the checkpoint is not advanced.
 *
 * Snapshot semantics: the stored rows are a snapshot as of the last
 * successful runAll(). Reads (listQueue/countsByLayer/summarize/
 * getResult) serve that previous snapshot between runs, so an identity
 * demoted from apto (or dropped by a population/rules change) keeps
 * appearing until the next successful runAll() prunes it. The
 * checkpoint (option bakata_stage2_checkpoint_v1, autoload=false,
 * readback-verified) is a completion record ONLY — {done,
 * population_sha256, config_sha256 (the stage-2 config sha),
 * prequal_rules_version, evaluated_at} — not a skip gate: runAll()
 * always recomputes the full pass and skips unchanged rows via
 * matchesExisting(). A crash mid-run leaves the checkpoint untouched
 * (and prunes nothing) and a rerun redoes the pass idempotently
 * (already-written chunks skip). Callers must invoke install() before
 * runAll() (every in-repo entry point does); the evaluator itself does
 * not enforce it.
 *
 * commercial_authorized stays false in every stored record; this store
 * publishes no products, sends no orders and calls no provider.
 */
final class CommercialStage2Store
{
    public const TABLE_SUFFIX = 'bakata_stage2_result_v1';
    public const PREQUAL_TABLE_SUFFIX = 'bakata_prequal_result_v1';
    public const CATALOG_TABLE_SUFFIX = 'bakata_visible_catalog';
    public const CHECKPOINT_OPTION = 'bakata_stage2_checkpoint_v1';
    public const CONFIG_OPTION = 'bakata_stage2_config_v1';
    public const COST_PROVENANCE_OPTION = 'bakata_stage2_cost_provenance_v1';
    public const CONFIG_SCHEMA = 'bakata-stage2-config-v1';
    public const BOS_VERSION = 'bos-1.0.0';
    public const AJAX_ACTION = 'bakata_stage2_batch';
    public const ADMIN_POST_ACTION = 'bakata_stage2_save_config';
    public const NONCE_ACTION = 'bakata_stage2_save_config';
    public const COST_ADMIN_POST_ACTION = 'bakata_stage2_save_cost_declaration';
    public const COST_NONCE_ACTION = 'bakata_stage2_save_cost_declaration';

    private const COLUMNS = [
        'identity', 'prequal_evaluation_id', 'prequal_config_sha256',
        'population_sha256', 'stage2_config_sha256', 'bos_version',
        'stage1_status', 'opportunity', 'confidence', 'risk', 'pareto_layer',
        'pareto_stratum', 'pareto_track', 'gates', 'profitability',
        'evaluated_at', 'record_payload',
    ];
    private const INDEXES = [
        'PRIMARY' => ['identity'],
        'stage2_layer_opportunity' => ['pareto_layer', 'opportunity'],
        'stage2_confidence' => ['confidence'],
        'stage2_risk' => ['risk'],
    ];
    private const JSON_COLUMNS = ['gates', 'profitability'];
    private const SEAM_KEYS = [
        'latestChunk', 'aptoRows', 'loadExisting', 'upsert', 'deleteStale',
        'checkpointSave', 'resultRows', 'config', 'prequalConfig', 'now',
    ];

    private readonly mixed $wpdb;
    private readonly ?\Closure $latestChunkSeam;
    private readonly ?\Closure $aptoRowsSeam;
    private readonly ?\Closure $loadExistingSeam;
    private readonly ?\Closure $upsertSeam;
    private readonly ?\Closure $deleteStaleSeam;
    private readonly ?\Closure $checkpointSaveSeam;
    private readonly ?\Closure $resultRowsSeam;
    private readonly mixed $configSeam;
    private readonly bool $hasConfigSeam;
    private readonly mixed $prequalConfigSeam;
    private readonly bool $hasPrequalConfigSeam;
    private readonly ?\Closure $nowSeam;
    /** @var array<string,string>|null Per-run latest identity snapshot (P1-3). */
    private ?array $latestIdentitySnapshot = null;
    /** @var bool|null Whether binary identity collation makes strcmp paging exact. */
    private ?bool $latestSnapshotUsable = null;

    /**
     * @param mixed $wpdb WPDB handle for production defaults, or null when
     *                    every seam used by the called method is injected.
     * @param array<string,mixed> $seams See class docblock.
     */
    public function __construct(mixed $wpdb = null, array $seams = [])
    {
        foreach (array_keys($seams) as $key) {
            if (!in_array($key, self::SEAM_KEYS, true)) {
                throw new \InvalidArgumentException('Unknown stage-2 seam: ' . $key);
            }
        }
        $this->wpdb = $wpdb;
        $this->latestChunkSeam = self::seamClosure($seams, 'latestChunk');
        $this->aptoRowsSeam = self::seamClosure($seams, 'aptoRows');
        $this->loadExistingSeam = self::seamClosure($seams, 'loadExisting');
        $this->upsertSeam = self::seamClosure($seams, 'upsert');
        $this->deleteStaleSeam = self::seamClosure($seams, 'deleteStale');
        $this->checkpointSaveSeam = self::seamClosure($seams, 'checkpointSave');
        $this->resultRowsSeam = self::seamClosure($seams, 'resultRows');
        $this->nowSeam = self::seamClosure($seams, 'now');
        $this->hasConfigSeam = array_key_exists('config', $seams);
        $this->configSeam = $seams['config'] ?? null;
        $this->hasPrequalConfigSeam = array_key_exists('prequalConfig', $seams);
        $this->prequalConfigSeam = $seams['prequalConfig'] ?? null;
    }

    private static function seamClosure(array $seams, string $key): ?\Closure
    {
        if (!array_key_exists($key, $seams) || $seams[$key] === null) {
            return null;
        }
        if (!is_callable($seams[$key])) {
            throw new \InvalidArgumentException('Stage-2 seam must be callable: ' . $key);
        }
        return \Closure::fromCallable($seams[$key]);
    }

    // ------------------------------------------------------------------
    // Registration: WP-CLI, admin-ajax batch, admin-post config save.
    // ------------------------------------------------------------------

    public static function register(): void
    {
        add_action('wp_ajax_' . self::AJAX_ACTION, [self::class, 'ajaxBatch']);
        add_action('admin_post_' . self::ADMIN_POST_ACTION, [self::class, 'saveConfigAdminPost']);
        add_action('admin_post_' . self::COST_ADMIN_POST_ACTION, [self::class, 'saveCostDeclarationAdminPost']);

        // Precedent CommercialPrequalificationStore WP_CLI gate. CLI-only:
        // the WP-CLI user context (--user=<manage_options user>) is the
        // capability boundary; install() re-checks manage_options.
        //   wp bakata-stage2 eval [--simulate]
        // Without --simulate this installs (when needed) and runs the
        // single-pass runAll() to completion. --simulate runs
        // simulateCandidate() over the current config and writes no
        // result rows and no checkpoint (mirrors the stage-1 CLI, whose
        // simulate path likewise skips install()).
        if (defined('WP_CLI') && WP_CLI && class_exists('\\WP_CLI')) {
            \WP_CLI::add_command(
                'bakata-stage2 eval',
                static function (array $args, array $assocArgs): void {
                    if ($args !== []) {
                        \WP_CLI::error('This command does not accept arguments.');
                    }
                    foreach (array_keys($assocArgs) as $key) {
                        if (!in_array($key, ['simulate'], true)) {
                            \WP_CLI::error('Unknown flag: --' . $key);
                        }
                    }
                    $simulate = array_key_exists('simulate', $assocArgs);
                    if ($simulate && $assocArgs['simulate'] !== true) {
                        \WP_CLI::error('Flag --simulate does not accept a value.');
                    }
                    if (!function_exists('current_user_can') || !current_user_can('manage_options')) {
                        \WP_CLI::error('Commercial stage-2 evaluation requires manage_options (use --user=<administrator>).');
                    }
                    global $wpdb;
                    if (!isset($wpdb) || !$wpdb instanceof \wpdb) {
                        \WP_CLI::error('WordPress database connection unavailable.');
                    }
                    $store = new CommercialStage2Store($wpdb);
                    try {
                        if ($simulate) {
                            $config = CommercialStage2Store::loadConfig() ?? CommercialStage2Store::defaultConfig();
                            $summary = $store->simulateCandidate($config, time());
                            \WP_CLI::log((string) json_encode($summary, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES));
                            \WP_CLI::success('Commercial stage-2 simulation completed; no rows were written.');
                        } else {
                            $store->install();
                            $summary = $store->runAll();
                            \WP_CLI::log((string) json_encode($summary, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES));
                            \WP_CLI::success('Commercial stage-2 evaluation completed.');
                        }
                    } catch (\Throwable $e) {
                        $message = (string) preg_replace('/[\x00-\x1F\x7F]/', '', $e->getMessage());
                        if (strlen($message) > 300) {
                            $message = substr($message, 0, 300);
                        }
                        \WP_CLI::error('Commercial stage-2 evaluation failed: ' . get_class($e) . ': ' . $message);
                    }
                },
            );
        }
    }

    /**
     * One full single-pass run per request. Mirrors
     * CommercialPrequalificationStore::ajaxBatch (capability, POST,
     * check_ajax_referer nonce field, wp_send_json_*) plus the
     * GET_LOCK(...,0) skip-if-busy pattern; here a busy lock and any
     * failure both answer an empty 503. set_time_limit(120) is raised
     * (guarded) before the pass because a full run is unbounded; CLI
     * (WP-CLI / scripts/run-bakata-stage2-eval.php) remains the
     * preferred entry point for full runs, as ajax can still hit
     * web-server/proxy timeouts the PHP limit does not control.
     */
    public static function ajaxBatch(): void
    {
        if (!function_exists('current_user_can') || !current_user_can('manage_options')) wp_send_json_error([], 403);
        if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') wp_send_json_error([], 405);
        if (!check_ajax_referer(self::AJAX_ACTION, 'nonce', false)) wp_send_json_error([], 403);
        global $wpdb;
        if (!isset($wpdb) || !is_object($wpdb)) wp_send_json_error([], 503);

        $lock = 'bk_stage2_' . substr(hash('sha256', (defined('DB_NAME') ? DB_NAME : '') . ':' . $wpdb->prefix . self::TABLE_SUFFIX), 0, 48);
        $prior = method_exists($wpdb, 'suppress_errors') ? $wpdb->suppress_errors(true) : null;
        $locked = false;
        $busy = false;
        $error = false;
        $result = null;
        try {
            if ((string) $wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,0)', $lock)) !== '1') {
                $busy = true;
            } else {
                $locked = true;
                $store = new CommercialStage2Store($wpdb);
                $store->install();
                if (function_exists('set_time_limit')) {
                    set_time_limit(120);
                }
                $result = $store->runAll();
            }
        } catch (\Throwable) {
            $error = true;
        } finally {
            if ($locked) $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)', $lock));
            if (method_exists($wpdb, 'suppress_errors')) $wpdb->suppress_errors($prior);
        }
        if ($busy || $error || $result === null) wp_send_json_error([], 503);
        wp_send_json_success($result);
    }

    /**
     * Minimal stage-2 config write path (patterned on the stage-1
     * saveRulesAdminPost): manage_options + nonce, JSON `config` POST
     * field, engine validation, then redirect with bk_stage2_notice.
     * The Phase-4 UI owns the form; nonce/capability enforcement lives
     * here. The 256 KiB bound accommodates a declared per-identity
     * acquisition-cost map while still rejecting unbounded payloads.
     */
    public static function saveConfigAdminPost(): void
    {
        if (!function_exists('current_user_can') || !current_user_can('manage_options')
            || (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST')) {
            wp_die('Acceso no autorizado.', '', ['response' => 403]);
        }
        check_admin_referer(self::NONCE_ACTION);
        $notice = 'invalid';
        $simulate = isset($_POST['bk_stage2_simulate']);
        $raw = $_POST['config'] ?? null;
        if (is_string($raw) && strlen($raw) <= 262144 && function_exists('wp_unslash')) {
            $decoded = json_decode(wp_unslash($raw), true, 12);
            if (is_array($decoded)) {
                if ($simulate) {
                    // Read-only: the summary travels in a short-lived
                    // per-user transient; nothing is saved.
                    try {
                        $summary = (new CommercialStage2Store($GLOBALS['wpdb'] ?? null))->simulateCandidate($decoded, time());
                        if (function_exists('set_transient')) {
                            set_transient('bakata_stage2_sim_' . get_current_user_id(), $summary, 120);
                            $notice = 'simulated';
                        }
                    } catch (\Throwable) {
                        $notice = 'invalid';
                    }
                } elseif ((new CommercialStage2Store($GLOBALS['wpdb'] ?? null))->saveConfig($decoded)) {
                    $notice = 'saved';
                }
            }
        }
        $target = function_exists('wp_get_referer') ? wp_get_referer() : false;
        if (!is_string($target) || $target === '') {
            $target = admin_url('admin.php?page=bakata-visible-catalog');
        }
        wp_safe_redirect(add_query_arg('bk_stage2_notice', $notice, $target), 303);
        exit;
    }

    /**
     * Structured operator cost declaration. The existing JSON endpoint
     * remains available as an advanced compatibility path; this handler
     * builds the same engine config through CommercialCostDeclaration and
     * stores provenance in a separate option so provenance never changes
     * the profitability engine hash.
     */
    public static function saveCostDeclarationAdminPost(): void
    {
        if (!function_exists('current_user_can') || !current_user_can('manage_options')
            || (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST')) {
            wp_die('Acceso no autorizado.', '', ['response' => 403]);
        }
        check_admin_referer(self::COST_NONCE_ACTION);
        $ok = false;
        $draft = null;
        try {
            $rawValues = $_POST['bk_costs'] ?? [];
            $rawWarehouses = $_POST['bk_cost_warehouses_json'] ?? '';
            $rawUnitCosts = $_POST['bk_cost_unit_costs_json'] ?? '';
            $rawProvenance = $_POST['bk_cost_provenance'] ?? [];
            if (function_exists('wp_unslash')) {
                $rawValues = wp_unslash($rawValues);
                $rawWarehouses = wp_unslash($rawWarehouses);
                $rawUnitCosts = wp_unslash($rawUnitCosts);
                $rawProvenance = wp_unslash($rawProvenance);
            }
            if (!is_array($rawValues) || !is_array($rawProvenance)
                || !is_string($rawWarehouses) || !is_string($rawUnitCosts)) {
                throw new \InvalidArgumentException('Invalid cost declaration input.');
            }
            // Same 256 KiB bound as the JSON config path: the structured
            // handler must not accept unbounded payloads.
            $encodedInput = json_encode([$rawValues, $rawWarehouses, $rawUnitCosts, $rawProvenance]);
            if (!is_string($encodedInput) || strlen($encodedInput) > 262144) {
                throw new \InvalidArgumentException('Cost declaration input too large.');
            }
            $warehouses = self::decodeOptionalMap($rawWarehouses);
            $unitCosts = self::decodeOptionalMap($rawUnitCosts);
            if ($warehouses === null || $unitCosts === null) {
                throw new \InvalidArgumentException('Invalid cost declaration JSON.');
            }
            $provisional = !isset($_POST['bk_cost_provisional'])
                || (string) (function_exists('wp_unslash') ? wp_unslash($_POST['bk_cost_provisional']) : $_POST['bk_cost_provisional']) !== '0';
            $ok = self::saveCostDeclaration($rawValues, $warehouses, $unitCosts, $rawProvenance, $provisional);
            if (!$ok) {
                // Keep what the operator typed so the form can repopulate it.
                $draft = ['values' => $rawValues, 'warehouses' => $rawWarehouses,
                    'unit_costs' => $rawUnitCosts, 'provenance' => $rawProvenance,
                    'provisional' => $provisional];
            }
        } catch (\Throwable) {
            $ok = false;
        }
        if (!$ok && is_array($draft) && function_exists('set_transient')) {
            set_transient('bakata_stage2_cost_draft_' . get_current_user_id(), $draft, 300);
        }
        $target = function_exists('wp_get_referer') ? wp_get_referer() : false;
        if (!is_string($target) || $target === '') {
            $target = admin_url('admin.php?page=bakata-funnel');
        }
        wp_safe_redirect(add_query_arg('bk_stage2_notice', $ok ? 'saved' : 'invalid', $target), 303);
        exit;
    }

    // ------------------------------------------------------------------
    // Schema: pure SQL factory (testable without a DB) + gated install.
    // ------------------------------------------------------------------

    /**
     * Pure DDL factory. The table default is pinned explicitly to
     * utf8mb4 / utf8mb4_unicode_ci on every call (same pin as
     * CommercialPrequalificationStore::schemaSql: depending on the
     * $wpdb-supplied collate produced the legacy mixed-charset table
     * that mangled UTF-8 writes). Hash columns additionally carry
     * COLLATE utf8mb4_bin (binary comparison, no per-column
     * CHARACTER SET, so their charset follows the collate).
     *
     * @deprecated $charsetCollate is ignored (kept only for backward
     *             compatibility with existing callers/tests); the
     *             pinned suffix above always wins.
     */
    public static function schemaSql(string $table, string $charsetCollate = ''): string
    {
        if (preg_match('/\A[A-Za-z0-9_]{1,64}\z/D', $table) !== 1) {
            throw new \InvalidArgumentException('Invalid stage-2 table identifier.');
        }
        return "CREATE TABLE IF NOT EXISTS `$table` ("
            . "identity CHAR(64) COLLATE utf8mb4_bin NOT NULL, "
            . "prequal_evaluation_id CHAR(64) COLLATE utf8mb4_bin NOT NULL, "
            . "prequal_config_sha256 CHAR(64) COLLATE utf8mb4_bin NOT NULL, "
            . "population_sha256 CHAR(64) COLLATE utf8mb4_bin NOT NULL, "
            . "stage2_config_sha256 CHAR(64) COLLATE utf8mb4_bin NOT NULL, "
            . "bos_version VARCHAR(32) NOT NULL, "
            . "stage1_status VARCHAR(24) NOT NULL, "
            . "opportunity DECIMAL(5,2) NULL, "
            . "confidence DECIMAL(5,2) NULL, "
            . "risk DECIMAL(5,2) NULL, "
            . "pareto_layer INT NULL, "
            . "pareto_stratum VARCHAR(512) NULL, "
            . "pareto_track VARCHAR(16) NULL, "
            . "gates JSON NOT NULL, "
            . "profitability JSON NOT NULL, "
            . "evaluated_at BIGINT UNSIGNED NOT NULL, "
            . "record_payload LONGTEXT NOT NULL, "
            . "PRIMARY KEY (identity), "
            . "KEY stage2_layer_opportunity (pareto_layer, opportunity), "
            . "KEY stage2_confidence (confidence), "
            . "KEY stage2_risk (risk)"
            . ") ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci";
    }

    /**
     * Expected information_schema.COLUMNS definitions for verification:
     * COLUMN_TYPE (lowercase), IS_NULLABLE, CHARACTER_SET_NAME,
     * COLLATION_NAME. The JSON columns are special-cased (see
     * verifyColumnDefinitions): MySQL reports a JSON type, MariaDB
     * reports longtext + a json_valid() CHECK. pareto_layer and
     * evaluated_at are numeric with engine-varying display width;
     * only the type is pinned there.
     *
     * @return array<string,array{0:string,1:string,2:?string,3:?string}>
     */
    private const EXPECTED_COLUMNS = [
        'identity' => ['char(64)', 'NO', 'utf8mb4', 'utf8mb4_bin'],
        'prequal_evaluation_id' => ['char(64)', 'NO', 'utf8mb4', 'utf8mb4_bin'],
        'prequal_config_sha256' => ['char(64)', 'NO', 'utf8mb4', 'utf8mb4_bin'],
        'population_sha256' => ['char(64)', 'NO', 'utf8mb4', 'utf8mb4_bin'],
        'stage2_config_sha256' => ['char(64)', 'NO', 'utf8mb4', 'utf8mb4_bin'],
        'bos_version' => ['varchar(32)', 'NO', 'utf8mb4', 'utf8mb4_unicode_ci'],
        'stage1_status' => ['varchar(24)', 'NO', 'utf8mb4', 'utf8mb4_unicode_ci'],
        'opportunity' => ['decimal(5,2)', 'YES', null, null],
        'confidence' => ['decimal(5,2)', 'YES', null, null],
        'risk' => ['decimal(5,2)', 'YES', null, null],
        'pareto_layer' => ['int', 'YES', null, null],
        'pareto_stratum' => ['varchar(512)', 'YES', 'utf8mb4', 'utf8mb4_unicode_ci'],
        'pareto_track' => ['varchar(16)', 'YES', 'utf8mb4', 'utf8mb4_unicode_ci'],
        'gates' => ['', 'NO', 'utf8mb4', 'utf8mb4_bin'],
        'profitability' => ['', 'NO', 'utf8mb4', 'utf8mb4_bin'],
        'evaluated_at' => ['bigint unsigned', 'NO', null, null],
        'record_payload' => ['longtext', 'NO', 'utf8mb4', 'utf8mb4_unicode_ci'],
    ];

    /**
     * Capability-gated DDL; fails closed on incompatible pre-existing
     * schema. An existing table skips CREATE entirely (existence-first)
     * and proceeds directly to verification.
     *
     * Verification (fail-closed, distinct messages):
     *  - metadata query failure (no result + $db->last_error, or a null
     *    result) => 'Stage-2 schema metadata read failed.', never
     *    conflated with an incompatible schema;
     *  - engine / column names+order / index columns, uniqueness
     *    (Non_unique) or prefix lengths (Sub_part must be null) =>
     *    'Incompatible stage-2 schema.';
     *  - COLUMN_TYPE / IS_NULLABLE / EXTRA / COLUMN_DEFAULT mismatch =>
     *    'Incompatible stage-2 schema: column definition mismatch.';
     *  - CHARACTER_SET_NAME / COLLATION_NAME mismatch =>
     *    'Incompatible stage-2 schema: charset mismatch.';
     *  - gates/profitability JSON definition mismatch =>
     *    'Incompatible stage-2 schema: JSON definition mismatch.'
     *    MariaDB represents JSON as LONGTEXT (utf8mb4_bin) plus a
     *    json_valid() CHECK per JSON column, verified through
     *    SHOW CREATE TABLE; MySQL reports the json type directly.
     * Unexpected UNIQUE indexes are rejected (the upsert relies on
     * ON DUPLICATE KEY UPDATE firing on the identity primary key);
     * extra non-unique indexes are tolerated.
     */
    public function install(): void
    {
        if (!function_exists('current_user_can') || !current_user_can('manage_options')) {
            throw new \RuntimeException('Stage-2 schema setup requires administrator capability.');
        }
        $db = $this->requireWpdb();
        $table = $this->resultTable();
        $exists = method_exists($db, 'get_var') && method_exists($db, 'prepare') && method_exists($db, 'esc_like')
            && $db->get_var($db->prepare('SHOW TABLES LIKE %s', $db->esc_like($table))) === $table;
        if ((string) ($db->last_error ?? '') !== '') {
            throw new \RuntimeException('Stage-2 schema metadata read failed.');
        }
        if (!$exists && $db->query(self::schemaSql($table)) === false) {
            throw new \RuntimeException('Stage-2 schema setup failed.');
        }
        $status = $db->get_row($db->prepare('SHOW TABLE STATUS WHERE Name = %s', $table), ARRAY_A);
        if (!is_array($status)) {
            throw new \RuntimeException(((string) ($db->last_error ?? '')) !== ''
                ? 'Stage-2 schema metadata read failed.'
                : 'Incompatible stage-2 schema.');
        }
        if (strcasecmp((string) ($status['Engine'] ?? ''), 'InnoDB') !== 0) {
            throw new \RuntimeException('Incompatible stage-2 schema.');
        }
        $columns = $db->get_results("SHOW COLUMNS FROM `$table`", ARRAY_A);
        if (!is_array($columns) || (string) ($db->last_error ?? '') !== '') {
            throw new \RuntimeException('Stage-2 schema metadata read failed.');
        }
        $fields = array_map(static fn($row): string => (string) ($row['Field'] ?? ''), $columns);
        if ($fields !== self::COLUMNS) {
            throw new \RuntimeException('Incompatible stage-2 schema.');
        }
        $this->verifyColumnDefinitions($db, $table);
        $indexRows = $db->get_results("SHOW INDEX FROM `$table`", ARRAY_A);
        if (!is_array($indexRows) || (string) ($db->last_error ?? '') !== '') {
            throw new \RuntimeException('Stage-2 schema metadata read failed.');
        }
        $grouped = [];
        foreach ($indexRows as $row) {
            $grouped[(string) ($row['Key_name'] ?? '')][] = [
                (int) ($row['Seq_in_index'] ?? 0), (string) ($row['Column_name'] ?? ''),
                (int) ($row['Non_unique'] ?? -1), $row['Sub_part'] ?? null,
            ];
        }
        foreach ($grouped as &$seq) {
            usort($seq, static fn(array $a, array $b): int => $a[0] <=> $b[0]);
        }
        unset($seq);
        foreach (self::INDEXES as $name => $cols) {
            $actual = isset($grouped[$name]) ? array_column($grouped[$name], 1) : null;
            if ($actual !== $cols) {
                throw new \RuntimeException('Incompatible stage-2 schema.');
            }
            $expectedNonUnique = $name === 'PRIMARY' ? 0 : 1;
            foreach ($grouped[$name] as $entry) {
                if ($entry[2] !== $expectedNonUnique || $entry[3] !== null) {
                    throw new \RuntimeException('Incompatible stage-2 schema.');
                }
            }
        }
        foreach ($grouped as $name => $entries) {
            if (!isset(self::INDEXES[$name]) && ($entries[0][2] ?? -1) === 0) {
                throw new \RuntimeException('Incompatible stage-2 schema: unexpected unique index.');
            }
        }
    }

    /**
     * information_schema.COLUMNS comparison + SHOW CREATE TABLE check
     * for the MariaDB JSON representation of gates/profitability.
     * MariaDB 11.x is the supported target; the native-`json` type
     * branch is retained for MySQL portability.
     */
    private function verifyColumnDefinitions(object $db, string $table): void
    {
        $rows = $db->get_results($db->prepare(
            'SELECT COLUMN_NAME, ORDINAL_POSITION, COLUMN_TYPE, DATA_TYPE, IS_NULLABLE, '
            . 'CHARACTER_SET_NAME, COLLATION_NAME, EXTRA, COLUMN_DEFAULT '
            . 'FROM information_schema.COLUMNS '
            . 'WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s ORDER BY ORDINAL_POSITION ASC',
            $table), ARRAY_A);
        if (!is_array($rows) || (string) ($db->last_error ?? '') !== '') {
            throw new \RuntimeException('Stage-2 schema metadata read failed.');
        }
        $names = array_map(static fn($row): string => (string) ($row['COLUMN_NAME'] ?? ''), $rows);
        if ($names !== self::COLUMNS) {
            throw new \RuntimeException('Incompatible stage-2 schema.');
        }
        $jsonLongtextColumns = [];
        foreach ($rows as $row) {
            $name = (string) ($row['COLUMN_NAME'] ?? '');
            [$type, $nullable, $charset, $collation] = self::EXPECTED_COLUMNS[$name];
            $actualType = strtolower((string) ($row['COLUMN_TYPE'] ?? ''));
            $actualDataType = strtolower((string) ($row['DATA_TYPE'] ?? ''));
            $isJsonColumn = in_array($name, self::JSON_COLUMNS, true);
            if ($isJsonColumn && ($actualType === 'json' || $actualDataType === 'json')) {
                // Native JSON type (MySQL): charset/collation are
                // reported null there, so accept before that comparison.
                continue;
            }
            $columnDefault = $row['COLUMN_DEFAULT'] ?? null;
            // MariaDB reports the implicit default of nullable numeric
            // columns as the string 'NULL' (not SQL NULL); normalize it.
            if ((string) ($row['EXTRA'] ?? '') !== ''
                || ($columnDefault !== null && strcasecmp((string) $columnDefault, 'NULL') !== 0)) {
                throw new \RuntimeException('Incompatible stage-2 schema: column definition mismatch.');
            }
            $actualCharset = ($row['CHARACTER_SET_NAME'] ?? null) === null ? null : strtolower((string) $row['CHARACTER_SET_NAME']);
            $actualCollation = ($row['COLLATION_NAME'] ?? null) === null ? null : strtolower((string) $row['COLLATION_NAME']);
            if ($actualCharset !== $charset || $actualCollation !== $collation) {
                throw new \RuntimeException('Incompatible stage-2 schema: charset mismatch.');
            }
            if (strtoupper((string) ($row['IS_NULLABLE'] ?? '')) !== $nullable) {
                throw new \RuntimeException('Incompatible stage-2 schema: column definition mismatch.');
            }
            if ($isJsonColumn) {
                if ($actualType === 'longtext' || $actualDataType === 'longtext') {
                    $jsonLongtextColumns[] = $name;
                    continue;
                }
                throw new \RuntimeException('Incompatible stage-2 schema: JSON definition mismatch.');
            }
            if ($name === 'evaluated_at') {
                if (preg_match('/\Abigint(\(\d+\))? unsigned\z/D', $actualType) !== 1) {
                    throw new \RuntimeException('Incompatible stage-2 schema: column definition mismatch.');
                }
                continue;
            }
            if ($name === 'pareto_layer') {
                if (preg_match('/\Aint(\(\d+\))?\z/D', $actualType) !== 1) {
                    throw new \RuntimeException('Incompatible stage-2 schema: column definition mismatch.');
                }
                continue;
            }
            if ($actualType !== $type) {
                throw new \RuntimeException('Incompatible stage-2 schema: column definition mismatch.');
            }
        }
        if ($jsonLongtextColumns !== []) {
            $create = $db->get_row("SHOW CREATE TABLE `$table`", ARRAY_A);
            if (!is_array($create) || (string) ($db->last_error ?? '') !== '') {
                throw new \RuntimeException('Stage-2 schema metadata read failed.');
            }
            $createSql = (string) ($create['Create Table'] ?? '');
            foreach ($jsonLongtextColumns as $jsonColumn) {
                // Require the backtick-quoted column inside the CHECK
                // (json_valid(`gates`) / json_valid(`profitability`)).
                // Residual, accepted: a spoofed COMMENT on the column
                // containing this exact CHECK text could theoretically
                // satisfy the text search, but writing a COMMENT needs
                // ALTER/DDL privilege, which is the trust boundary here
                // (only the manage_options-gated install() path runs DDL).
                if (preg_match('/CHECK\s*\(\s*json_valid\s*\(\s*`' . $jsonColumn . '`\s*\)\s*\)/i', $createSql) !== 1) {
                    throw new \RuntimeException('Incompatible stage-2 schema: JSON definition mismatch.');
                }
            }
        }
    }

    // ------------------------------------------------------------------
    // Config: stage-2 option (fail-closed) + defaults + persistence.
    // ------------------------------------------------------------------

    /**
     * Skeleton only: profitability costs are the engine's own null
     * skeleton (provisional, computes nothing) and both BOS floors are
     * null, so G1/G2 come out 'not_configured' until an operator
     * declares thresholds.
     */
    public static function defaultConfig(): array
    {
        return [
            'schema' => self::CONFIG_SCHEMA,
            'profitability' => CommercialProfitability::defaultConfig(),
            'bos' => [
                'version' => self::BOS_VERSION,
                'floor_confidence' => null,
                'ceiling_risk' => null,
            ],
        ];
    }

    /**
     * Fail-closed: exact keys at every level, the profitability part
     * validated by CommercialProfitability::validateConfig(), BOS
     * version pinned to bos-1.0.0 and floors nullable ints 0..100.
     * Returns the canonical (validated) config or null.
     */
    public static function validateConfig(mixed $config): ?array
    {
        if (!is_array($config)
            || !self::exactKeys($config, ['schema', 'profitability', 'bos'])
            || ($config['schema'] ?? null) !== self::CONFIG_SCHEMA
            || !is_array($config['bos'] ?? null)
            || !self::exactKeys($config['bos'], ['version', 'floor_confidence', 'ceiling_risk'])
            || ($config['bos']['version'] ?? null) !== self::BOS_VERSION
            || !self::optFloor($config['bos']['floor_confidence'] ?? null)
            || !self::optFloor($config['bos']['ceiling_risk'] ?? null)
        ) {
            return null;
        }
        $profitability = CommercialProfitability::validateConfig($config['profitability'] ?? null);
        if ($profitability === null) {
            return null;
        }
        return [
            'schema' => self::CONFIG_SCHEMA,
            'profitability' => $profitability,
            'bos' => [
                'version' => self::BOS_VERSION,
                'floor_confidence' => $config['bos']['floor_confidence'],
                'ceiling_risk' => $config['bos']['ceiling_risk'],
            ],
        ];
    }

    private static function optFloor(mixed $value): bool
    {
        return $value === null || (is_int($value) && $value >= 0 && $value <= 100);
    }

    /** Reads the JSON-string option; fails closed to null on missing/invalid. */
    public static function loadConfig(): ?array
    {
        if (!function_exists('get_option')) {
            return null;
        }
        try {
            $raw = get_option(self::CONFIG_OPTION);
        } catch (\Throwable) {
            return null;
        }
        if (is_array($raw)) {
            return self::validateConfig($raw);
        }
        if (!is_string($raw) || $raw === '') {
            return null;
        }
        $decoded = json_decode($raw, true, 12);
        return is_array($decoded) ? self::validateConfig($decoded) : null;
    }

    /** Reads the separately stored operator provenance; invalid data fails closed. */
    public static function loadCostProvenance(): array
    {
        return self::costProvenanceStatus() === 'current'
            ? (self::loadCostProvenanceEnvelope()['groups'] ?? [])
            : [];
    }

    /**
     * 'absent' (nothing stored), 'current' (bound to the live config) or
     * 'stale' (kept, but the config changed afterwards, e.g. via the JSON
     * path). The data is never silently deleted; the UI shows the state.
     */
    public static function costProvenanceStatus(): string
    {
        $envelope = self::loadCostProvenanceEnvelope();
        if ($envelope === null) {
            return get_option(self::COST_PROVENANCE_OPTION, false) === false ? 'absent' : 'stale';
        }
        $config = self::loadConfig();
        if ($config === null) {
            return 'stale';
        }
        return hash_equals(
            (string) $envelope['profitability_config_sha256'],
            CommercialProfitability::configSha256($config['profitability'])
        ) ? 'current' : 'stale';
    }

    /** @return array{schema:string,profitability_config_sha256:string,groups:array}|null */
    public static function loadCostProvenanceEnvelope(): ?array
    {
        if (!function_exists('get_option')) {
            return null;
        }
        try {
            $raw = get_option(self::COST_PROVENANCE_OPTION);
        } catch (\Throwable) {
            return null;
        }
        if (is_string($raw)) {
            $raw = json_decode($raw, true, 12);
        }
        return CommercialCostDeclaration::validateProvenanceEnvelope($raw);
    }

    public static function configSha256(array $config): string
    {
        return hash('sha256', self::canonicalJson($config));
    }

    /**
     * Validates and persists to the stage-2 config option
     * (autoload=false) with a strict readback check. Returns false and
     * leaves the option untouched when the config is invalid. Callers
     * outside saveConfigAdminPost own nonce/capability enforcement.
     */
    public function saveConfig(array $config): bool
    {
        $valid = self::validateConfig($config);
        if ($valid === null || !function_exists('update_option') || !function_exists('get_option')) {
            return false;
        }
        try {
            $json = json_encode($valid, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
            if (!is_string($json)) {
                return false;
            }
            update_option(self::CONFIG_OPTION, $json, false);
            return get_option(self::CONFIG_OPTION) === $json;
        } catch (\Throwable) {
            return false;
        }
    }

    /**
     * Validates and persists the structured operator declaration and its
     * provenance. Both payloads are validated before either option is
     * changed. A failed readback restores the previous option values.
     *
     * @param array<string,mixed> $values Sparse profitability fields.
     * @param array<string,mixed> $byWarehouse Exact warehouse => bundle map.
     * @param array<string,mixed> $unitCosts Identity/external_id => COP map.
     * @param array<string,mixed> $provenance Per-group provenance map.
     */
    public static function saveCostDeclaration(
        array $values,
        array $byWarehouse,
        array $unitCosts,
        array $provenance,
        bool $provisional = true
    ): bool {
        if (!function_exists('update_option') || !function_exists('get_option')) {
            return false;
        }
        $profitability = CommercialCostDeclaration::buildConfig(
            $values,
            $byWarehouse,
            $unitCosts,
            null,
            $provisional
        );
        $cleanProvenance = CommercialCostDeclaration::validateProvenance(
            self::normalizeCostProvenanceInput($provenance)
        );
        if ($profitability === null || $cleanProvenance === null) {
            return false;
        }
        $current = self::loadConfig();
        if ($current === null) {
            // Never overwrite an unreadable config with the skeleton: that
            // would silently drop recoverable BOS floors.
            if (get_option(self::CONFIG_OPTION, false) !== false) {
                return false;
            }
            $current = self::defaultConfig();
        }
        // Keep the declared version: the structured form must not reset it.
        $currentVersion = $current['profitability']['config_version'] ?? null;
        if (is_string($currentVersion)
            && preg_match('/\Aprofitability-\d+\.\d+\.\d+\z/D', $currentVersion) === 1
        ) {
            $profitability['config_version'] = $currentVersion;
        }
        $full = self::validateConfig([
            'schema' => self::CONFIG_SCHEMA,
            'profitability' => $profitability,
            'bos' => $current['bos'],
        ]);
        if ($full === null) {
            return false;
        }
        $configJson = json_encode($full, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
        $provenanceJson = json_encode([
            'schema' => CommercialCostDeclaration::SCHEMA,
            'profitability_config_sha256' => CommercialProfitability::configSha256($profitability),
            'groups' => $cleanProvenance,
        ], JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
        if (!is_string($configJson) || !is_string($provenanceJson)) {
            return false;
        }
        $lock = null;
        $locked = false;
        $db = $GLOBALS['wpdb'] ?? null;
        try {
            if (is_object($db) && method_exists($db, 'get_var') && method_exists($db, 'prepare')) {
                $lock = 'bk_stage2_cfg_' . substr(hash('sha256', (defined('DB_NAME') ? DB_NAME : '') . ':' . self::CONFIG_OPTION), 0, 40);
                $locked = (string) $db->get_var($db->prepare('SELECT GET_LOCK(%s,3)', $lock)) === '1';
                if (!$locked) {
                    return false;
                }
            }
            $priorConfig = get_option(self::CONFIG_OPTION, false);
            $priorProvenance = get_option(self::COST_PROVENANCE_OPTION, false);
            update_option(self::CONFIG_OPTION, $configJson, false);
            update_option(self::COST_PROVENANCE_OPTION, $provenanceJson, false);
            $saved = get_option(self::CONFIG_OPTION) === $configJson
                && get_option(self::COST_PROVENANCE_OPTION) === $provenanceJson;
            if ($saved) {
                return true;
            }
            // Restore only what this request actually wrote: a concurrent
            // winner's value must never be overwritten by this loser.
            self::restoreOption(self::CONFIG_OPTION, $priorConfig, $configJson);
            self::restoreOption(self::COST_PROVENANCE_OPTION, $priorProvenance, $provenanceJson);
            return false;
        } catch (\Throwable) {
            return false;
        } finally {
            if ($locked && $lock !== null && is_object($db) && method_exists($db, 'get_var') && method_exists($db, 'prepare')) {
                $db->get_var($db->prepare('SELECT RELEASE_LOCK(%s)', $lock));
            }
        }
    }

    /** @return array<string,mixed>|null */
    private static function decodeOptionalMap(string $raw): ?array
    {
        $decoded = CommercialCostDeclaration::decodeAdvancedMap($raw);
        return $decoded === false ? null : $decoded;
    }

    /** Converts HTML-safe scenario group names back to contract keys. */
    private static function normalizeCostProvenanceInput(array $input): array
    {
        $map = [
            'scenarios_conservative' => 'scenarios.conservative',
            'scenarios_base' => 'scenarios.base',
            'scenarios_favorable' => 'scenarios.favorable',
        ];
        $out = [];
        foreach ($input as $key => $value) {
            $canonical = is_string($key) && isset($map[$key]) ? $map[$key] : $key;
            if (isset($out[$canonical])) {
                throw new \InvalidArgumentException('Duplicate cost provenance group.');
            }
            // "No declarada" clears the whole group even when dependent
            // fields are still prefilled by the form.
            if (is_array($value) && (string) ($value['class'] ?? '') === '') {
                continue;
            }
            $out[$canonical] = $value;
        }
        return $out;
    }

    /**
     * Compare-and-restore: only reverts when the option still holds the
     * exact value this request wrote ($written), so a concurrent winner's
     * saved value is never clobbered by a loser's rollback.
     */
    private static function restoreOption(string $key, mixed $prior, mixed $written): void
    {
        try {
            if (get_option($key, false) !== $written) {
                return;
            }
            if ($prior === false && function_exists('delete_option')) {
                delete_option($key);
            } elseif (function_exists('update_option')) {
                update_option($key, $prior, false);
            }
        } catch (\Throwable) {
            // The caller already failed closed; do not expose a partial error.
        }
    }

    // ------------------------------------------------------------------
    // Record -> DB row mapping (pure).
    // ------------------------------------------------------------------

    /**
     * Maps a full stage-2 record to its table row (column order and
     * types as in schemaSql). DECIMAL indexes are formatted to 2dp
     * strings; gates/profitability/record_payload are JSON strings.
     */
    public static function rowFromRecord(array $record): array
    {
        $indexes = is_array($record['indexes'] ?? null) ? $record['indexes'] : [];
        $pareto = is_array($record['pareto'] ?? null) ? $record['pareto'] : [];
        $stratum = $record['pareto_stratum'] ?? ($pareto['stratum'] ?? null);
        $track = $record['pareto_track'] ?? ($pareto['track'] ?? null);
        $layer = $record['pareto_layer'] ?? ($pareto['layer'] ?? null);
        return [
            'identity' => (string) ($record['identity'] ?? ''),
            'prequal_evaluation_id' => (string) ($record['prequal_evaluation_id'] ?? ''),
            'prequal_config_sha256' => (string) ($record['prequal_config_sha256'] ?? ''),
            'population_sha256' => (string) ($record['population_sha256'] ?? ''),
            'stage2_config_sha256' => (string) ($record['stage2_config_sha256'] ?? ''),
            'bos_version' => (string) ($record['bos_version'] ?? self::BOS_VERSION),
            'stage1_status' => (string) ($record['stage1_status'] ?? ''),
            'opportunity' => self::decimalString($record['opportunity'] ?? ($indexes['O'] ?? null)),
            'confidence' => self::decimalString($record['confidence'] ?? ($indexes['C'] ?? null)),
            'risk' => self::decimalString($record['risk'] ?? ($indexes['R'] ?? null)),
            'pareto_layer' => is_int($layer) ? $layer : (is_string($layer) && preg_match('/\A-?[0-9]+\z/D', $layer) === 1 ? (int) $layer : null),
            'pareto_stratum' => is_string($stratum) && $stratum !== '' ? self::truncate($stratum, 512) : null,
            'pareto_track' => is_string($track) && $track !== '' ? self::truncate($track, 16) : null,
            'gates' => (string) (json_encode(is_array($record['gates'] ?? null) ? $record['gates'] : [], JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) ?: '[]'),
            'profitability' => (string) (json_encode(is_array($record['profitability'] ?? null) ? $record['profitability'] : [], JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) ?: '[]'),
            'evaluated_at' => (int) ($record['evaluated_at'] ?? 0),
            'record_payload' => (string) (json_encode($record, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) ?: ''),
        ];
    }

    private static function decimalString(mixed $value): ?string
    {
        if (is_int($value) || is_float($value)) {
            if (is_float($value) && !is_finite($value)) {
                return null;
            }
            return number_format((float) $value, 2, '.', '');
        }
        if (is_string($value) && preg_match('/\A-?[0-9]+(\.[0-9]+)?\z/D', trim($value)) === 1) {
            return number_format((float) trim($value), 2, '.', '');
        }
        return null;
    }

    // ------------------------------------------------------------------
    // Evaluation: single pass over aptos, BOS over the full population.
    // ------------------------------------------------------------------

    /**
     * Evaluates every stage-1 apto at the current prequal
     * rules_version: BOS indexes over the full latest catalog
     * population, Pareto layers over aptos only, profitability per
     * scenario. Upserts changed rows in chunks of $batchSize, then
     * prunes stored rows outside the current validated apto item set,
     * and only after the whole pass (upserts + prune) succeeds saves
     * the checkpoint. The checkpoint is a completion record only, NOT
     * a skip gate: every call recomputes the full pass and skips
     * unchanged rows via matchesExisting(). Throws a RuntimeException
     * on a stage-2 BOS version mismatch (see assertBosVersionTie()).
     *
     * population_sha256 is the SHA-256 of the sorted
     * "identity|observed_at|digest" lines (joined with "\n", no
     * trailing newline) of the validated latest-per-identity
     * population included in the BOS basis.
     *
     * @return array{scanned:int,changed:int,skipped:int,anomalies:int,done:bool,evaluated_at:int,population:int,population_sha256:string,stage2_config_sha256:string,bos_version:string,counts_by_gate:array{G1_fail:int,G2_fail:int,not_configured:int},counts_by_layer:array<int,int>}
     */
    public function runAll(?int $batchSize = 100): array
    {
        self::assertBosVersionTie();
        $batchSize = max(1, min(1000, $batchSize ?? 100));
        $config = $this->resolveStage2Config();
        $asOf = $this->resolveNow();
        $result = $this->computeEvaluations($config, $asOf);
        $items = $result['items'];

        $changed = 0;
        $skipped = 0;
        foreach (array_chunk($items, $batchSize) as $chunkItems) {
            $identities = array_map(static fn(array $item): string => $item['identity'], $chunkItems);
            $existing = $this->callLoadExisting($identities);
            $changedRows = [];
            foreach ($chunkItems as $item) {
                $prior = $existing[$item['identity']] ?? null;
                if (is_array($prior) && self::matchesExisting($prior, $item['dbRow'])) {
                    ++$skipped;
                    continue;
                }
                $changedRows[] = $item['dbRow'];
                ++$changed;
            }
            if ($changedRows !== []) {
                $this->callUpsert($changedRows);
            }
        }

        // Snapshot prune: drop every stored row that is not part of
        // this run's validated apto item set (apto->non-apto demotions,
        // rules-version/population changes). Runs only after all
        // upserts succeeded and before the checkpoint advances; a
        // failure here throws and leaves the checkpoint untouched.
        $this->callDeleteStale(array_map(
            static fn(array $item): string => $item['identity'], $items));

        $this->saveCheckpoint([
            'done' => true,
            'population_sha256' => $result['population_sha256'],
            'config_sha256' => $result['stage2_config_sha256'],
            'prequal_rules_version' => $result['prequal_rules_version'],
            'evaluated_at' => $asOf,
        ]);

        $gateCounts = ['G1_fail' => 0, 'G2_fail' => 0, 'not_configured' => 0];
        $layerCounts = [];
        foreach ($items as $item) {
            self::addGateCounts($gateCounts, $item['gates']);
            $layer = $item['dbRow']['pareto_layer'] ?? null;
            if (is_int($layer) && $layer >= 1) {
                $layerCounts[$layer] = ($layerCounts[$layer] ?? 0) + 1;
            }
        }
        ksort($layerCounts, SORT_NUMERIC);

        return [
            'scanned' => $result['scanned'],
            'changed' => $changed,
            'skipped' => $skipped,
            'anomalies' => $result['anomalies'],
            'done' => true,
            'evaluated_at' => $asOf,
            'population' => $result['population'],
            'population_sha256' => $result['population_sha256'],
            'stage2_config_sha256' => $result['stage2_config_sha256'],
            'bos_version' => (string) $config['bos']['version'],
            'counts_by_gate' => $gateCounts,
            'counts_by_layer' => $layerCounts,
        ];
    }

    /**
     * Read-only candidate evaluation: the same computation in memory,
     * writing no result rows and no checkpoint. Invalid candidate:
     * 'valid' => false with zeroed counts and empty queue. A stage-2
     * BOS version mismatch throws (see assertBosVersionTie()) instead
     * of returning a result, exactly as in runAll().
     *
     * @return array{valid:bool,stage2_config_sha256:?string,bos_version:?string,population:int,population_sha256:?string,apto_count:int,anomalies:int,counts_by_gate:array{G1_fail:int,G2_fail:int,not_configured:int},counts_by_layer:array<int,int>,queue_identities:list<string>,index_availability:array{O:int,C:int,R:int},profitability_availability:array{computed:int,insufficient_cost_data:int},evaluated_at:int}
     */
    public function simulateCandidate(array $candidateConfig, int $asOf): array
    {
        self::assertBosVersionTie();
        $validated = self::validateConfig($candidateConfig);
        if ($validated === null) {
            return [
                'valid' => false,
                'stage2_config_sha256' => null,
                'bos_version' => null,
                'population' => 0,
                'population_sha256' => null,
                'apto_count' => 0,
                'anomalies' => 0,
                'counts_by_gate' => ['G1_fail' => 0, 'G2_fail' => 0, 'not_configured' => 0],
                'counts_by_layer' => [],
                'queue_identities' => [],
                'index_availability' => ['O' => 0, 'C' => 0, 'R' => 0],
                'profitability_availability' => ['computed' => 0, 'insufficient_cost_data' => 0],
                'evaluated_at' => $asOf,
            ];
        }

        $result = $this->computeEvaluations($validated, $asOf);
        $items = $result['items'];
        $gateCounts = ['G1_fail' => 0, 'G2_fail' => 0, 'not_configured' => 0];
        $layerCounts = [];
        $indexAvailability = ['O' => 0, 'C' => 0, 'R' => 0];
        $profitComputed = 0;
        foreach ($items as $item) {
            self::addGateCounts($gateCounts, $item['gates']);
            $layer = $item['dbRow']['pareto_layer'] ?? null;
            if (is_int($layer) && $layer >= 1) {
                $layerCounts[$layer] = ($layerCounts[$layer] ?? 0) + 1;
            }
            foreach (['O', 'C', 'R'] as $index) {
                if (($item['record']['indexes'][$index] ?? null) !== null) {
                    ++$indexAvailability[$index];
                }
            }
            if (self::profitabilityComputed($item['record']['profitability'])) {
                ++$profitComputed;
            }
        }
        ksort($layerCounts, SORT_NUMERIC);

        // Carry store/external_id top-level for the queueCompare
        // tie-break so sorting does not decode record_payload per compare.
        $queueRows = array_map(static function (array $item): array {
            $row = $item['dbRow'];
            $row['store'] = (string) ($item['record']['store'] ?? '');
            $row['external_id'] = (string) ($item['record']['external_id'] ?? '');
            return $row;
        }, $items);
        usort($queueRows, static fn(array $a, array $b): int => self::queueCompare($a, $b));
        $queueIdentities = array_map(static fn(array $row): string => (string) $row['identity'], $queueRows);

        return [
            'valid' => true,
            'stage2_config_sha256' => $result['stage2_config_sha256'],
            'bos_version' => (string) $validated['bos']['version'],
            'population' => $result['population'],
            'population_sha256' => $result['population_sha256'],
            'apto_count' => count($items),
            'anomalies' => $result['anomalies'],
            'counts_by_gate' => $gateCounts,
            'counts_by_layer' => $layerCounts,
            'queue_identities' => $queueIdentities,
            'index_availability' => $indexAvailability,
            'profitability_availability' => [
                'computed' => $profitComputed,
                'insufficient_cost_data' => count($items) - $profitComputed,
            ],
            'evaluated_at' => $asOf,
        ];
    }

    /**
     * Shared in-memory computation for runAll()/simulateCandidate().
     * Reads only (latestChunk + aptoRows seams / production readers);
     * writes nothing.
     *
     * @return array{items:list<array>,anomalies:int,scanned:int,population:int,population_sha256:string,stage2_config_sha256:string,prequal_rules_version:string}
     */
    private function computeEvaluations(array $stage2Config, int $asOf): array
    {
        // Every full pass recomputes the latest-identity snapshot: a reused
        // store instance must never evaluate a later run against an earlier
        // catalog snapshot.
        $this->latestIdentitySnapshot = null;
        $this->latestSnapshotUsable = null;
        $prequalConfig = $this->resolvePrequalConfig();
        $rulesVersion = (string) $prequalConfig['rules_version'];
        $stage2Sha = self::configSha256($stage2Config);
        $anomalies = 0;

        $aptoRows = $this->callAptoRows($rulesVersion);
        $scanned = count($aptoRows);
        usort($aptoRows, static function (mixed $a, mixed $b): int {
            $ia = is_array($a) && is_string($a['identity'] ?? null) ? $a['identity'] : '';
            $ib = is_array($b) && is_string($b['identity'] ?? null) ? $b['identity'] : '';
            return strcmp($ia, $ib);
        });
        $aptoSet = [];
        foreach ($aptoRows as $row) {
            if (is_array($row) && is_string($row['identity'] ?? null) && $row['identity'] !== '') {
                $aptoSet[$row['identity']] = true;
            }
        }

        // Full latest population, normalized row by row; raw payloads
        // are dropped immediately and never retained.
        $population = [];
        $normalizedByIdentity = [];
        $populationLines = [];
        $seenIdentities = [];
        $cursor = null;
        $batches = 0;
        while (true) {
            if (++$batches > 10000) {
                throw new \RuntimeException('Stage-2 population scan did not terminate.');
            }
            $chunk = $this->callLatestChunk($cursor, 500);
            if ($chunk === []) {
                break;
            }
            foreach ($chunk as $row) {
                if (!is_array($row)
                    || !is_string($row['identity'] ?? null) || $row['identity'] === ''
                    || !is_string($row['observed_at'] ?? null)
                    || !is_string($row['digest'] ?? null)
                    || (!is_string($row['payload'] ?? null) && !is_array($row['payload'] ?? null))) {
                    ++$anomalies;
                    continue;
                }
                $payload = $row['payload'];
                if (is_array($payload)) {
                    $encoded = json_encode($payload, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
                    $payload = is_string($encoded) ? $encoded : '';
                }
                if (!hash_equals($row['digest'], hash('sha256', $payload))) {
                    ++$anomalies;
                    continue;
                }
                if (isset($seenIdentities[$row['identity']])) {
                    ++$anomalies;
                    continue;
                }
                $seenIdentities[$row['identity']] = true;
                $normalized = CommercialPrequalification::normalize($row);
                unset($row['payload']);
                $normalized['identity'] = $row['identity'];
                $normalized['observed_at'] = $row['observed_at'];
                $normalized['digest'] = $row['digest'];
                if (isset($aptoSet[$row['identity']])) {
                    $normalized['stage1_status'] = 'apto';
                }
                $population[] = $normalized;
                $normalizedByIdentity[$row['identity']] = $normalized;
                $populationLines[] = $row['identity'] . '|' . $row['observed_at'] . '|' . $row['digest'];
            }
            $last = $chunk[count($chunk) - 1];
            $nextCursor = is_array($last) && is_string($last['identity'] ?? null) ? $last['identity'] : null;
            if (count($chunk) < 500) {
                break;
            }
            if ($nextCursor === null || $nextCursor === $cursor) {
                throw new \RuntimeException('Stage-2 population scan did not terminate.');
            }
            $cursor = $nextCursor;
        }
        sort($populationLines, SORT_STRING);
        $populationSha = hash('sha256', implode("\n", $populationLines));

        // BOS over the whole population; only apto rows are retained.
        $bosResult = OpportunityScore::compute($population, $asOf, [
            'confidence_floor' => $stage2Config['bos']['floor_confidence'],
            'risk_ceiling' => $stage2Config['bos']['ceiling_risk'],
        ]);
        unset($population);
        $bosByIdentity = [];
        foreach (($bosResult['rows'] ?? []) as $bosRow) {
            if (is_array($bosRow) && is_string($bosRow['identity'] ?? null) && isset($aptoSet[$bosRow['identity']])) {
                $bosByIdentity[$bosRow['identity']] = $bosRow;
            }
        }
        $bosManifest = is_array($bosResult['manifest'] ?? null) ? $bosResult['manifest'] : [];
        unset($bosResult);

        // Validate apto rows against the population snapshot.
        $candidates = [];
        foreach ($aptoRows as $aptoRow) {
            if (!is_array($aptoRow)
                || !is_string($aptoRow['identity'] ?? null)
                || preg_match('/\A[a-f0-9]{64}\z/D', $aptoRow['identity']) !== 1
                || (isset($aptoRow['status']) && $aptoRow['status'] !== 'apto')
                || !is_string($aptoRow['observed_at'] ?? null)
                || !is_string($aptoRow['digest'] ?? null)) {
                ++$anomalies;
                continue;
            }
            $identity = $aptoRow['identity'];
            $normalized = $normalizedByIdentity[$identity] ?? null;
            if (!is_array($normalized)
                || $normalized['observed_at'] !== $aptoRow['observed_at']
                || $normalized['digest'] !== $aptoRow['digest']) {
                ++$anomalies;
                continue;
            }
            $evaluationId = self::aptoField($aptoRow, 'evaluation_id', 'prequal_evaluation_id');
            $prequalConfigSha = self::aptoField($aptoRow, 'config_sha256', 'prequal_config_sha256');
            if (!is_string($evaluationId) || preg_match('/\A[a-f0-9]{64}\z/D', $evaluationId) !== 1
                || !is_string($prequalConfigSha) || preg_match('/\A[a-f0-9]{64}\z/D', $prequalConfigSha) !== 1) {
                ++$anomalies;
                continue;
            }
            $candidates[] = [
                'identity' => $identity,
                'normalized' => $normalized,
                'evaluation_id' => $evaluationId,
                'prequal_config_sha256' => $prequalConfigSha,
            ];
        }

        // Pareto layers over aptos only.
        $paretoInput = array_map(static fn(array $c): array => $c['normalized'], $candidates);
        $paretoResult = OpportunityScore::paretoLayers($paretoInput);
        $paretoByIdentity = is_array($paretoResult['by_identity'] ?? null) ? $paretoResult['by_identity'] : [];

        $items = [];
        foreach ($candidates as $candidate) {
            $identity = $candidate['identity'];
            $bosRow = $bosByIdentity[$identity] ?? null;
            if (!is_array($bosRow)) {
                ++$anomalies;
                continue;
            }
            $normalized = $candidate['normalized'];
            $paretoEntry = $paretoByIdentity[$identity] ?? null;
            $profitability = CommercialProfitability::evaluate(
                $normalized, $stage2Config['profitability'], $asOf);
            $gates = is_array($bosRow['gates'] ?? null) ? $bosRow['gates'] : [
                'G0' => true, 'G1' => 'not_configured', 'G2' => 'not_configured',
            ];
            $indexes = is_array($bosRow['indexes'] ?? null) ? $bosRow['indexes'] : [
                'O' => $bosRow['O'] ?? null, 'C' => $bosRow['C'] ?? null, 'R' => $bosRow['R'] ?? null,
            ];
            $categories = is_array($normalized['categories'] ?? null) ? $normalized['categories'] : [];
            $record = [
                'schema' => 'bakata-stage2-result-v1',
                'identity' => $identity,
                'prequal_evaluation_id' => $candidate['evaluation_id'],
                'prequal_config_sha256' => $candidate['prequal_config_sha256'],
                'prequal_rules_version' => $rulesVersion,
                'population_sha256' => $populationSha,
                'stage2_config_sha256' => $stage2Sha,
                'bos_version' => (string) $stage2Config['bos']['version'],
                'stage1_status' => 'apto',
                'indexes' => [
                    'O' => $indexes['O'] ?? null,
                    'C' => $indexes['C'] ?? null,
                    'R' => $indexes['R'] ?? null,
                ],
                'opportunity' => $indexes['O'] ?? null,
                'confidence' => $indexes['C'] ?? null,
                'risk' => $indexes['R'] ?? null,
                'pareto_layer' => is_array($paretoEntry) ? ($paretoEntry['layer'] ?? null) : null,
                'pareto_stratum' => is_array($paretoEntry) ? ($paretoEntry['stratum'] ?? null) : null,
                'pareto_track' => is_array($paretoEntry) ? ($paretoEntry['track'] ?? null) : null,
                'pareto' => is_array($paretoEntry) ? $paretoEntry : null,
                'gates' => $gates,
                'profitability' => $profitability,
                'bos' => $bosRow,
                'bos_manifest' => $bosManifest,
                'category_key' => $categories === [] ? null : hash('sha256', implode(',', array_map(
                    static fn(string $c): string => self::lower(trim($c)), $categories))),
                'provider_key' => self::providerKeyOf($normalized),
                'external_id' => (string) ($normalized['external_id'] ?? ''),
                'sku' => $normalized['sku'] ?? null,
                'store' => (string) ($normalized['store'] ?? ''),
                'supplier_store_id' => $normalized['supplier_store_id'] ?? null,
                'categories' => $categories,
                'evaluated_at' => $asOf,
                'commercial_authorized' => false,
            ];
            $items[] = [
                'identity' => $identity,
                'record' => $record,
                'dbRow' => self::rowFromRecord($record),
                'gates' => $gates,
            ];
        }

        return [
            'items' => $items,
            'anomalies' => $anomalies,
            'scanned' => $scanned,
            'population' => count($seenIdentities),
            'population_sha256' => $populationSha,
            'stage2_config_sha256' => $stage2Sha,
            'prequal_rules_version' => $rulesVersion,
        ];
    }

    /** Stage-1 provider key: supplier_store_id when present, else store. */
    private static function providerKeyOf(array $normalized): ?string
    {
        $provider = $normalized['supplier_store_id'] ?? null;
        if (!is_string($provider) || trim($provider) === '') {
            $store = $normalized['store'] ?? null;
            $provider = is_string($store) && trim($store) !== '' ? trim($store) : null;
        } else {
            $provider = trim($provider);
        }
        return $provider === null ? null : self::truncate($provider, 64);
    }

    /**
     * Reads a stage-1 field from the apto row top level or, failing
     * that, from its decoded record_payload (production shape).
     */
    private static function aptoField(array $aptoRow, string $key, string $alternateKey): mixed
    {
        if (isset($aptoRow[$key]) && is_string($aptoRow[$key]) && $aptoRow[$key] !== '') {
            return $aptoRow[$key];
        }
        if (isset($aptoRow[$alternateKey]) && is_string($aptoRow[$alternateKey]) && $aptoRow[$alternateKey] !== '') {
            return $aptoRow[$alternateKey];
        }
        $payload = $aptoRow['record_payload'] ?? null;
        if (is_string($payload) && $payload !== '') {
            $decoded = json_decode($payload, true, 12);
            if (is_array($decoded)) {
                foreach ([$key, $alternateKey] as $k) {
                    if (isset($decoded[$k]) && is_string($decoded[$k]) && $decoded[$k] !== '') {
                        return $decoded[$k];
                    }
                }
            }
        } elseif (is_array($payload)) {
            foreach ([$key, $alternateKey] as $k) {
                if (isset($payload[$k]) && is_string($payload[$k]) && $payload[$k] !== '') {
                    return $payload[$k];
                }
            }
        }
        return null;
    }

    /**
     * Changed-only comparison: an existing row is skipped only when
     * every identity-defining field matches the candidate DB row AND
     * the computed values match: opportunity/confidence/risk
     * (decimal-normalized string compare), pareto_layer, gates and
     * profitability (canonical decoded compare). Including the BOS
     * indexes is what makes the comparison clock-aware: BOS C1 derives
     * from the evaluation clock (age in days vs asOf), so a later run
     * whose day boundary moved a row's confidence re-evaluates that
     * row even though every identity field still matches. The
     * evaluated_at column stays out of the key (as do evaluated_at
     * timestamps nested inside the profitability JSON, stripped before
     * the canonical compare): a skipped row keeps its stored
     * evaluated_at — and its whole stored record_payload — untouched,
     * which is the honest snapshot behaviour.
     */
    private static function matchesExisting(array $prior, array $candidateRow): bool
    {
        foreach (['prequal_evaluation_id', 'prequal_config_sha256', 'population_sha256', 'stage2_config_sha256', 'bos_version'] as $column) {
            $priorValue = $prior[$column] ?? null;
            $candidateValue = $candidateRow[$column] ?? null;
            if (!is_string($priorValue) && !is_int($priorValue)) {
                return false;
            }
            if ((string) $priorValue !== (string) ($candidateValue ?? '')) {
                return false;
            }
        }
        foreach (['opportunity', 'confidence', 'risk'] as $column) {
            if (self::decimalString($prior[$column] ?? null) !== self::decimalString($candidateRow[$column] ?? null)) {
                return false;
            }
        }
        if (self::normalizedLayerValue($prior['pareto_layer'] ?? null) !== self::normalizedLayerValue($candidateRow['pareto_layer'] ?? null)) {
            return false;
        }
        if (!self::jsonFieldMatches($prior['gates'] ?? null, $candidateRow['gates'] ?? null, false)) {
            return false;
        }
        if (!self::jsonFieldMatches($prior['profitability'] ?? null, $candidateRow['profitability'] ?? null, true)) {
            return false;
        }
        return true;
    }

    private static function normalizedLayerValue(mixed $value): ?int
    {
        if (is_int($value)) {
            return $value;
        }
        if (is_string($value) && preg_match('/\A-?[0-9]+\z/D', $value) === 1) {
            return (int) $value;
        }
        if (is_float($value) && is_finite($value) && floor($value) === $value) {
            return (int) $value;
        }
        return null;
    }

    /**
     * Canonical decoded equality for a JSON column (the deterministic
     * canonicalJson()/canonicalize() encoding already used for config
     * hashes): MariaDB may reorder JSON keys or reformat numbers on
     * storage, so raw string compare would flap. When $stripTimestamps
     * is set, evaluated_at keys at any depth are removed first (see
     * matchesExisting()).
     */
    private static function jsonFieldMatches(mixed $priorValue, mixed $candidateValue, bool $stripTimestamps): bool
    {
        $priorDecoded = self::decodeJsonField($priorValue);
        $candidateDecoded = self::decodeJsonField($candidateValue);
        if ($priorDecoded === null || $candidateDecoded === null) {
            return false;
        }
        if ($stripTimestamps) {
            $priorDecoded = self::stripEvaluatedAtKeys($priorDecoded);
            $candidateDecoded = self::stripEvaluatedAtKeys($candidateDecoded);
        }
        return self::canonicalJson($priorDecoded) === self::canonicalJson($candidateDecoded);
    }

    private static function stripEvaluatedAtKeys(mixed $value): mixed
    {
        if (!is_array($value)) {
            return $value;
        }
        if (array_is_list($value)) {
            return array_map(static fn(mixed $item): mixed => self::stripEvaluatedAtKeys($item), $value);
        }
        $out = [];
        foreach ($value as $key => $item) {
            if ($key === 'evaluated_at') {
                continue;
            }
            $out[$key] = self::stripEvaluatedAtKeys($item);
        }
        return $out;
    }

    /**
     * Hard tie between this store's pinned BOS version and the engine's:
     * a divergence means rows would be stamped with a version the
     * computing engine does not claim, so runAll()/simulateCandidate()
     * refuse to proceed. (No equivalent tie exists for profitability:
     * CommercialProfitability exposes no VERSION constant to compare
     * against — only its SCHEMA and the config_version literal/regex —
     * and the stage-2 config sha already covers config_version
     * changes inside the validated config.)
     */
    private static function assertBosVersionTie(): void
    {
        if (self::BOS_VERSION !== OpportunityScore::VERSION) {
            throw new \RuntimeException(
                'Stage-2 BOS version mismatch: store pins ' . self::BOS_VERSION
                . ', OpportunityScore::VERSION is ' . OpportunityScore::VERSION . '.');
        }
    }

    private static function addGateCounts(array &$counts, array $gates): void
    {
        if (($gates['G1'] ?? null) === 'fail') {
            ++$counts['G1_fail'];
        }
        if (($gates['G2'] ?? null) === 'fail') {
            ++$counts['G2_fail'];
        }
        if (($gates['G1'] ?? null) === 'not_configured' || ($gates['G2'] ?? null) === 'not_configured') {
            ++$counts['not_configured'];
        }
    }

    /**
     * A row counts as profitability-computed when its base scenario
     * computed (the headline scenario); every other row counts as
     * insufficient_cost_data.
     */
    private static function profitabilityComputed(mixed $profitability): bool
    {
        return is_array($profitability)
            && is_array($profitability['base'] ?? null)
            && ($profitability['base']['status'] ?? null) === 'computed';
    }

    // ------------------------------------------------------------------
    // Aggregates / reads (contract for the stage-2 UI).
    // ------------------------------------------------------------------

    /**
     * @return array<int,int> pareto_layer => count, ascending; unrankable (null) rows are excluded.
     *         Both paths group every non-null layer (the SQL IS NOT NULL
     *         bucketing includes a hypothetical layer 0, and the seam
     *         branch now mirrors that instead of dropping layer 0).
     */
    public function countsByLayer(): array
    {
        if ($this->resultRowsSeam !== null) {
            $counts = [];
            foreach ($this->seamResultRows() as $row) {
                $layer = self::normalizeResultRow($row)['pareto_layer'];
                if (is_int($layer)) {
                    $counts[$layer] = ($counts[$layer] ?? 0) + 1;
                }
            }
            ksort($counts, SORT_NUMERIC);
            return $counts;
        }
        if (!$this->prodResultTableExists()) {
            return [];
        }
        $db = $this->requireWpdb();
        $table = $this->resultTable();
        // No placeholders to bind: the $table identifier is already
        // regex-validated by resultTable(), so the SQL goes to
        // get_results() directly (wpdb::query() returns a row count,
        // not a result set, so it cannot replace get_results() here).
        $rows = $db->get_results(
            "SELECT pareto_layer, COUNT(*) AS n FROM `$table` WHERE pareto_layer IS NOT NULL GROUP BY pareto_layer ORDER BY pareto_layer ASC", ARRAY_A);
        if (!is_array($rows) || $db->last_error !== '') {
            throw new \RuntimeException('Stage-2 layer count read failed.');
        }
        $counts = [];
        foreach ($rows as $row) {
            $counts[(int) ($row['pareto_layer'] ?? 0)] = (int) ($row['n'] ?? 0);
        }
        ksort($counts, SORT_NUMERIC);
        return $counts;
    }

    /**
     * Keyset page over the evaluated apto queue, ordered layer asc,
     * opportunity desc, confidence desc, risk asc, store asc,
     * external_id asc, identity asc, with NULLs last in every numeric
     * key (the OpportunityScore::queueOrder methodology order).
     *
     * $categoryKey/$providerKey are the stage-1 key derivations stored
     * in each record (category_key = sha256 of normalized joined
     * categories; provider_key = supplier_store_id else store).
     * $cursor is an opaque token from queueCursorForRow() (the last row
     * of the previous page); a plain identity of the last seen row is
     * also accepted. Malformed cursors throw InvalidArgumentException.
     *
     * Production paging is two-phase: phase A reads only the scalar
     * sort keys (identity/pareto_layer/O/C/R plus category_key/
     * provider_key/store/external_id extracted in SQL, never
     * record_payload), applies the retained PHP recheck filter, the
     * tuple cursor (layer/O/C/R/store/external_id/identity) and the
     * limit; phase B then reads the remaining table columns for at
     * most $limit identities and returns them in phase-A order.
     * Memory therefore scales with the page, not with the filtered
     * set, while order/filter/cursor semantics are unchanged. The
     * seam path keeps the same semantics over seam rows.
     *
     * @return list<array> Result-table rows (table column shape;
     *                     gates/profitability remain JSON strings;
     *                     record_payload is null on the production
     *                     payload-free path — use getResult() for the
     *                     full record) plus the resolved queue keys
     *                     category_key/provider_key/store/external_id.
     */
    public function listQueue(
        ?int $layer = null,
        ?string $categoryKey = null,
        ?string $providerKey = null,
        ?string $cursor = null,
        int $limit = 50,
    ): array {
        if ($layer !== null && $layer < 1) {
            throw new \InvalidArgumentException('Invalid stage-2 pareto layer.');
        }
        $limit = max(1, min(500, $limit));
        if ($this->resultRowsSeam !== null) {
            $rows = array_map(static fn(array $row): array => self::normalizeQueueRow($row), $this->seamResultRows());
            $rows = self::filterQueueRows($rows, $layer, $categoryKey, $providerKey);
            usort($rows, static fn(array $a, array $b): int => self::queueCompare($a, $b));
            $rows = self::applyQueueCursor($rows, $cursor);
            return array_slice($rows, 0, $limit);
        }
        if (!$this->prodResultTableExists()) {
            return [];
        }
        $db = $this->requireWpdb();
        $table = $this->resultTable();
        $columns = array_values(array_diff(self::COLUMNS, ['record_payload']));
        $keyColumns = ", JSON_UNQUOTE(JSON_EXTRACT(record_payload, '$.category_key')) AS category_key"
            . ", JSON_UNQUOTE(JSON_EXTRACT(record_payload, '$.provider_key')) AS provider_key"
            . ", JSON_UNQUOTE(JSON_EXTRACT(record_payload, '$.store')) AS store"
            . ", JSON_UNQUOTE(JSON_EXTRACT(record_payload, '$.external_id')) AS external_id";
        $where = ' WHERE 1 = 1';
        $args = [];
        if ($layer !== null) {
            $where .= ' AND pareto_layer = %d';
            $args[] = $layer;
        }
        if ($categoryKey !== null) {
            $where .= " AND JSON_UNQUOTE(JSON_EXTRACT(record_payload, '$.category_key')) = %s";
            $args[] = $categoryKey;
        }
        if ($providerKey !== null) {
            $where .= " AND JSON_UNQUOTE(JSON_EXTRACT(record_payload, '$.provider_key')) = %s";
            $args[] = $providerKey;
        }
        $order = ' ORDER BY (pareto_layer IS NULL) ASC, pareto_layer ASC,'
            . ' (opportunity IS NULL) ASC, opportunity DESC,'
            . ' (confidence IS NULL) ASC, confidence DESC,'
            . ' (risk IS NULL) ASC, risk ASC,'
            . " COALESCE(JSON_UNQUOTE(JSON_EXTRACT(record_payload, '$.store')), '') ASC,"
            . " COALESCE(JSON_UNQUOTE(JSON_EXTRACT(record_payload, '$.external_id')), '') ASC,"
            . ' identity ASC';
        // Phase A: page selection over scalar sort keys only. A row here is
        // equivalent to a full projection row for filtering, cursor and
        // ordering (those never read gates/profitability/record_payload).
        $selectKeys = 'SELECT identity,pareto_layer,opportunity,confidence,risk' . $keyColumns;
        $keySql = $selectKeys . " FROM `$table`" . $where . $order;
        $keyRows = $db->get_results($args === [] ? $keySql : $db->prepare($keySql, ...$args), ARRAY_A);
        if (!is_array($keyRows) || $db->last_error !== '') {
            throw new \RuntimeException('Stage-2 queue read failed.');
        }
        $rows = array_map(static fn(array $row): array => self::normalizeQueueRow($row), $keyRows);
        // Belt-and-braces PHP filter with the same criteria over the
        // extracted queue keys: guards against JSON_EXTRACT
        // null/coercion quirks on stored text.
        $rows = self::filterQueueRows($rows, $layer, $categoryKey, $providerKey);
        $rows = self::applyQueueCursor($rows, $cursor);
        $rows = array_slice($rows, 0, $limit);
        if ($rows === []) {
            return [];
        }
        // Phase B: fetch the remaining columns only for the page identities
        // and return them in the phase-A order.
        $ids = array_map(static fn(array $row): string => (string) $row['identity'], $rows);
        // sku is display-only for the page (the queue table has no sku column).
        $pageSql = 'SELECT ' . implode(',', $columns) . $keyColumns
            . ", JSON_UNQUOTE(JSON_EXTRACT(record_payload, '$.sku')) AS sku"
            . " FROM `$table` WHERE identity IN (" . implode(',', array_fill(0, count($ids), '%s')) . ')';
        $pageRows = $db->get_results($db->prepare($pageSql, ...$ids), ARRAY_A);
        if (!is_array($pageRows) || $db->last_error !== '') {
            throw new \RuntimeException('Stage-2 queue read failed.');
        }
        $byIdentity = [];
        foreach ($pageRows as $row) {
            $normalized = self::normalizeQueueRow($row);
            $byIdentity[(string) $normalized['identity']] = $normalized;
        }
        $out = [];
        foreach ($ids as $id) {
            if (!isset($byIdentity[$id])) {
                throw new \RuntimeException('Stage-2 queue read failed.');
            }
            $out[] = $byIdentity[$id];
        }
        return $out;
    }

    /**
     * Opaque keyset cursor for a queue row (tuple of its sort keys).
     * Pass the last row of the previous page to continue after it.
     */
    public static function queueCursorForRow(array $row): string
    {
        $identity = $row['identity'] ?? null;
        if (!is_string($identity) || preg_match('/\A[a-f0-9]{64}\z/D', $identity) !== 1) {
            throw new \InvalidArgumentException('Invalid stage-2 identity.');
        }
        $tuple = [
            'layer' => self::queueLayerOf($row),
            'opportunity' => self::decimalString(self::queueIndexOf($row, 'O')),
            'confidence' => self::decimalString(self::queueIndexOf($row, 'C')),
            'risk' => self::decimalString(self::queueIndexOf($row, 'R')),
            'store' => self::queueStringOf($row, 'store'),
            'external_id' => self::queueStringOf($row, 'external_id'),
            'identity' => $identity,
        ];
        $json = json_encode($tuple, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
        if (!is_string($json)) {
            throw new \InvalidArgumentException('Invalid stage-2 queue cursor.');
        }
        return rtrim(strtr(base64_encode($json), '+/', '-_'), '=');
    }

    /**
     * Full stored record for one identity, or null. Returns the
     * decoded record_payload when it is a valid record for that
     * identity; otherwise the normalized table row.
     */
    public function getResult(string $identity): ?array
    {
        if (preg_match('/\A[a-f0-9]{64}\z/D', $identity) !== 1) {
            throw new \InvalidArgumentException('Invalid stage-2 identity.');
        }
        if ($this->resultRowsSeam !== null) {
            foreach ($this->seamResultRows() as $row) {
                if ((string) ($row['identity'] ?? '') === $identity) {
                    $normalized = self::normalizeResultRow($row);
                    return self::decodedRecord($normalized) ?? $normalized;
                }
            }
            return null;
        }
        if (!$this->prodResultTableExists()) {
            return null;
        }
        $db = $this->requireWpdb();
        $table = $this->resultTable();
        $row = $db->get_row($db->prepare(
            'SELECT ' . implode(',', self::COLUMNS) . " FROM `$table` WHERE identity = %s",
            $identity), ARRAY_A);
        if ($db->last_error !== '') {
            throw new \RuntimeException('Stage-2 result read failed.');
        }
        if (!is_array($row)) {
            return null;
        }
        $normalized = self::normalizeResultRow($row);
        return self::decodedRecord($normalized) ?? $normalized;
    }

    /**
     * @return array{total_aptos_evaluated:int,layers:array<int,int>,gates:array{G1_fail:int,G2_fail:int,not_configured:int},index_availability:array{O:int,C:int,R:int},profitability_availability:array{computed:int,insufficient_cost_data:int}}
     *         layers holds only rankable layers (unrankable rows are in
     *         total but in no layer bucket); not_configured counts
     *         rows where G1 or G2 is not configured; a row counts as
     *         profitability-computed when its base scenario computed.
     */
    public function summarize(): array
    {
        if ($this->resultRowsSeam !== null) {
            $rows = array_map(static fn(array $row): array => self::normalizeResultRow($row), $this->seamResultRows());
            return self::summarizeRows($rows);
        }
        if (!$this->prodResultTableExists()) {
            return self::summarizeRows([]);
        }
        $db = $this->requireWpdb();
        $table = $this->resultTable();
        // The PHP path falls back to record_payload when a JSON column is
        // not a decodable array/object. Detect those (schema-invalid) rows
        // first and keep the exact legacy path for them instead of
        // approximating the fallback in SQL.
        $needsFallback = $db->get_var(
            "SELECT COUNT(*) FROM `$table` WHERE NOT JSON_VALID(gates)"
            . " OR LEFT(TRIM(gates), 1) NOT IN ('{', '[')"
            . " OR (profitability IS NOT NULL AND (NOT JSON_VALID(profitability)"
            . " OR LEFT(TRIM(profitability), 1) NOT IN ('{', '[')))");
        if ($needsFallback === null || $db->last_error !== '') {
            throw new \RuntimeException('Stage-2 summary read failed.');
        }
        if ((int) $needsFallback > 0) {
            // identity is selected so the decodedRecord() identity check
            // in the gates/profitability fallback can pass.
            $rows = $db->get_results(
                "SELECT identity,opportunity,confidence,risk,pareto_layer,gates,profitability,record_payload FROM `$table`", ARRAY_A);
            if (!is_array($rows) || $db->last_error !== '') {
                throw new \RuntimeException('Stage-2 summary read failed.');
            }
            $rows = array_map(static fn(array $row): array => self::normalizeResultRow($row), $rows);
            return self::summarizeRows($rows);
        }
        // Payload-free aggregate: sumarizeRows() over the same columns
        // reduces exactly to these counts (no formulas move here).
        $agg = $db->get_row(
            "SELECT COUNT(*) AS total,"
            . " SUM(opportunity IS NOT NULL) AS o,"
            . " SUM(confidence IS NOT NULL) AS c,"
            . " SUM(risk IS NOT NULL) AS r,"
            . " SUM(JSON_UNQUOTE(JSON_EXTRACT(gates, '$.G1')) = 'fail') AS g1_fail,"
            . " SUM(JSON_UNQUOTE(JSON_EXTRACT(gates, '$.G2')) = 'fail') AS g2_fail,"
            . " SUM(JSON_UNQUOTE(JSON_EXTRACT(gates, '$.G1')) = 'not_configured'"
            . " OR JSON_UNQUOTE(JSON_EXTRACT(gates, '$.G2')) = 'not_configured') AS not_configured,"
            . " SUM(JSON_UNQUOTE(JSON_EXTRACT(profitability, '$.base.status')) = 'computed') AS profit"
            . " FROM `$table`", ARRAY_A);
        $layerRows = $db->get_results(
            "SELECT pareto_layer, COUNT(*) AS n FROM `$table` WHERE pareto_layer IS NOT NULL AND pareto_layer >= 1"
            . " GROUP BY pareto_layer ORDER BY pareto_layer ASC", ARRAY_A);
        if (!is_array($agg) || !is_array($layerRows) || $db->last_error !== '') {
            throw new \RuntimeException('Stage-2 summary read failed.');
        }
        $layers = [];
        foreach ($layerRows as $row) {
            $layers[(int) ($row['pareto_layer'] ?? 0)] = (int) ($row['n'] ?? 0);
        }
        ksort($layers, SORT_NUMERIC);
        $total = (int) ($agg['total'] ?? 0);
        $computed = (int) ($agg['profit'] ?? 0);
        return [
            'total_aptos_evaluated' => $total,
            'layers' => $layers,
            'gates' => [
                'G1_fail' => (int) ($agg['g1_fail'] ?? 0),
                'G2_fail' => (int) ($agg['g2_fail'] ?? 0),
                'not_configured' => (int) ($agg['not_configured'] ?? 0),
            ],
            'index_availability' => [
                'O' => (int) ($agg['o'] ?? 0),
                'C' => (int) ($agg['c'] ?? 0),
                'R' => (int) ($agg['r'] ?? 0),
            ],
            'profitability_availability' => [
                'computed' => $computed,
                'insufficient_cost_data' => $total - $computed,
            ],
        ];
    }

    private static function summarizeRows(array $rows): array
    {
        $layers = [];
        $gates = ['G1_fail' => 0, 'G2_fail' => 0, 'not_configured' => 0];
        $indexAvailability = ['O' => 0, 'C' => 0, 'R' => 0];
        $profitComputed = 0;
        foreach ($rows as $row) {
            $layer = $row['pareto_layer'] ?? null;
            if (is_int($layer) && $layer >= 1) {
                $layers[$layer] = ($layers[$layer] ?? 0) + 1;
            }
            self::addGateCounts($gates, self::gatesOfRow($row));
            if (($row['opportunity'] ?? null) !== null) {
                ++$indexAvailability['O'];
            }
            if (($row['confidence'] ?? null) !== null) {
                ++$indexAvailability['C'];
            }
            if (($row['risk'] ?? null) !== null) {
                ++$indexAvailability['R'];
            }
            if (self::profitabilityComputed(self::profitabilityOfRow($row))) {
                ++$profitComputed;
            }
        }
        ksort($layers, SORT_NUMERIC);
        return [
            'total_aptos_evaluated' => count($rows),
            'layers' => $layers,
            'gates' => $gates,
            'index_availability' => $indexAvailability,
            'profitability_availability' => [
                'computed' => $profitComputed,
                'insufficient_cost_data' => count($rows) - $profitComputed,
            ],
        ];
    }

    private static function gatesOfRow(array $row): array
    {
        $gates = self::decodeJsonField($row['gates'] ?? null);
        if ($gates !== null) {
            return $gates;
        }
        $record = self::decodedRecord($row);
        return is_array($record['gates'] ?? null) ? $record['gates'] : [];
    }

    private static function profitabilityOfRow(array $row): mixed
    {
        $profitability = self::decodeJsonField($row['profitability'] ?? null);
        if ($profitability !== null) {
            return $profitability;
        }
        $record = self::decodedRecord($row);
        return $record['profitability'] ?? null;
    }

    private static function decodeJsonField(mixed $value): ?array
    {
        if (is_array($value)) {
            return $value;
        }
        if (is_string($value) && $value !== '') {
            $decoded = json_decode($value, true, 12);
            return is_array($decoded) ? $decoded : null;
        }
        return null;
    }

    private static function decodedRecord(array $row): ?array
    {
        $record = self::decodeJsonField($row['record_payload'] ?? null);
        if ($record === null) {
            return null;
        }
        if (isset($record['identity']) && (string) $record['identity'] !== (string) ($row['identity'] ?? '')) {
            return null;
        }
        return $record;
    }

    /**
     * Normalizes a row for listQueue(): the table columns plus the
     * resolved queue keys. Each queue key comes from the decoded
     * record_payload when it carries a usable value there, falling
     * back to the row's top-level key (hand-built seam rows may carry
     * category_key/provider_key/store/external_id as plain extra
     * fields; the production payload-free SELECT carries them as
     * extracted top-level aliases with no record_payload at all).
     */
    private static function normalizeQueueRow(array $row): array
    {
        $out = self::normalizeResultRow($row);
        $record = self::decodedRecord($out);
        $out['category_key'] = self::resolvedQueueKey($row, $record, 'category_key');
        $out['provider_key'] = self::resolvedQueueKey($row, $record, 'provider_key');
        $out['store'] = self::resolvedQueueKey($row, $record, 'store') ?? '';
        $out['external_id'] = self::resolvedQueueKey($row, $record, 'external_id') ?? '';
        $out['sku'] = self::resolvedQueueKey($row, $record, 'sku') ?? '';
        return $out;
    }

    private static function resolvedQueueKey(array $row, ?array $record, string $key): ?string
    {
        if (is_array($record) && array_key_exists($key, $record)) {
            $recordValue = $record[$key];
            if (is_string($recordValue) && $recordValue !== '') {
                return $recordValue;
            }
            if (is_int($recordValue)) {
                return (string) $recordValue;
            }
        }
        $topValue = $row[$key] ?? null;
        if (is_string($topValue)) {
            return $topValue;
        }
        if (is_int($topValue)) {
            return (string) $topValue;
        }
        return null;
    }

    // Queue ordering / filtering / cursor plumbing (shared by the seam
    // and production paths so both honour the same contract).

    private static function queueLayerOf(array $row): ?int
    {
        $candidates = [
            $row['pareto_layer'] ?? null,
            $row['layer'] ?? null,
            is_array($row['pareto'] ?? null) ? ($row['pareto']['layer'] ?? null) : null,
        ];
        foreach ($candidates as $candidate) {
            if (is_int($candidate)) {
                return $candidate;
            }
            if (is_string($candidate) && preg_match('/\A-?[0-9]+\z/D', $candidate) === 1) {
                return (int) $candidate;
            }
        }
        return null;
    }

    private static function queueIndexOf(array $row, string $index): int|float|null
    {
        $column = ['O' => 'opportunity', 'C' => 'confidence', 'R' => 'risk'][$index];
        $value = $row[$column] ?? null;
        if ($value === null && is_array($row['indexes'] ?? null)) {
            $value = $row['indexes'][$index] ?? null;
        }
        if ($value === null) {
            $value = $row[$index] ?? null;
        }
        if (is_int($value) || is_float($value)) {
            return (is_float($value) && !is_finite($value)) ? null : $value;
        }
        if (is_string($value) && is_numeric($value)) {
            return (float) $value;
        }
        return null;
    }

    private static function cmpNullsLast(int|float|null $a, int|float|null $b, bool $ascending): int
    {
        if ($a === null && $b === null) {
            return 0;
        }
        if ($a === null) {
            return 1;
        }
        if ($b === null) {
            return -1;
        }
        return $ascending ? ($a <=> $b) : ($b <=> $a);
    }

    /**
     * Queue order aligned with OpportunityScore::queueOrder(): layer
     * asc (nulls last), O desc, C desc, R asc (nulls last in each),
     * then store asc, external_id asc, and identity asc as the final
     * tie-break. store/external_id come from the row top level when
     * present (normalized queue rows and cursor tuples carry them
     * there), else from the decoded record_payload, else ''.
     */
    private static function queueCompare(array $a, array $b): int
    {
        $cmp = self::cmpNullsLast(self::queueLayerOf($a), self::queueLayerOf($b), true);
        if ($cmp !== 0) {
            return $cmp;
        }
        $cmp = self::cmpNullsLast(self::queueIndexOf($a, 'O'), self::queueIndexOf($b, 'O'), false);
        if ($cmp !== 0) {
            return $cmp;
        }
        $cmp = self::cmpNullsLast(self::queueIndexOf($a, 'C'), self::queueIndexOf($b, 'C'), false);
        if ($cmp !== 0) {
            return $cmp;
        }
        $cmp = self::cmpNullsLast(self::queueIndexOf($a, 'R'), self::queueIndexOf($b, 'R'), true);
        if ($cmp !== 0) {
            return $cmp;
        }
        $cmp = strcmp(self::queueStringOf($a, 'store'), self::queueStringOf($b, 'store'));
        if ($cmp !== 0) {
            return $cmp;
        }
        $cmp = strcmp(self::queueStringOf($a, 'external_id'), self::queueStringOf($b, 'external_id'));
        if ($cmp !== 0) {
            return $cmp;
        }
        return strcmp((string) ($a['identity'] ?? ''), (string) ($b['identity'] ?? ''));
    }

    private static function queueStringOf(array $row, string $key): string
    {
        $value = $row[$key] ?? null;
        if (is_string($value) || is_int($value)) {
            return (string) $value;
        }
        $record = self::decodedRecord($row);
        $recordValue = is_array($record) ? ($record[$key] ?? null) : null;
        if (is_string($recordValue) || is_int($recordValue)) {
            return (string) $recordValue;
        }
        return '';
    }

    private static function queueKeyOfRow(array $row, string $key): ?string
    {
        return isset($row[$key]) && is_string($row[$key]) ? $row[$key] : null;
    }

    private static function filterQueueRows(array $rows, ?int $layer, ?string $categoryKey, ?string $providerKey): array
    {
        $out = [];
        foreach ($rows as $row) {
            if ($layer !== null && self::queueLayerOf($row) !== $layer) {
                continue;
            }
            if ($categoryKey !== null || $providerKey !== null) {
                $record = self::decodedRecord($row);
                // Normalized queue rows carry the resolved keys at the
                // top level (record_payload value when present, else
                // the top-level key — see normalizeQueueRow()); the
                // decoded-record read remains as a fallback for any
                // row that bypassed normalization.
                $rowCategoryKey = self::queueKeyOfRow($row, 'category_key')
                    ?? (is_array($record) && is_string($record['category_key'] ?? null) ? $record['category_key'] : null);
                $rowProviderKey = self::queueKeyOfRow($row, 'provider_key')
                    ?? (is_array($record) && is_string($record['provider_key'] ?? null) ? $record['provider_key'] : null);
                if ($categoryKey !== null && $rowCategoryKey !== $categoryKey) {
                    continue;
                }
                if ($providerKey !== null && $rowProviderKey !== $providerKey) {
                    continue;
                }
            }
            $out[] = $row;
        }
        return $out;
    }

    private static function applyQueueCursor(array $rows, ?string $cursor): array
    {
        if ($cursor === null) {
            return $rows;
        }
        if (preg_match('/\A[a-f0-9]{64}\z/D', $cursor) === 1) {
            foreach ($rows as $i => $row) {
                if ((string) ($row['identity'] ?? '') === $cursor) {
                    return array_slice($rows, $i + 1);
                }
            }
            throw new \InvalidArgumentException('Invalid stage-2 queue cursor.');
        }
        $decoded = base64_decode(strtr($cursor, '-_', '+/'), true);
        if (!is_string($decoded) || $decoded === '') {
            throw new \InvalidArgumentException('Invalid stage-2 queue cursor.');
        }
        $tuple = json_decode($decoded, true, 12);
        if (!is_array($tuple)
            || !isset($tuple['identity']) || !is_string($tuple['identity'])
            || preg_match('/\A[a-f0-9]{64}\z/D', $tuple['identity']) !== 1
            || !(($tuple['layer'] ?? null) === null || is_int($tuple['layer'] ?? null))
            || !(($tuple['opportunity'] ?? null) === null || is_string($tuple['opportunity'] ?? null))
            || !(($tuple['confidence'] ?? null) === null || is_string($tuple['confidence'] ?? null))
            || !(($tuple['risk'] ?? null) === null || is_string($tuple['risk'] ?? null))
            || !(($tuple['store'] ?? null) === null || is_string($tuple['store'] ?? null))
            || !(($tuple['external_id'] ?? null) === null || is_string($tuple['external_id'] ?? null))) {
            throw new \InvalidArgumentException('Invalid stage-2 queue cursor.');
        }
        $tupleRow = [
            'identity' => $tuple['identity'],
            'pareto_layer' => $tuple['layer'] ?? null,
            'opportunity' => ($tuple['opportunity'] ?? null) === null ? null : (float) $tuple['opportunity'],
            'confidence' => ($tuple['confidence'] ?? null) === null ? null : (float) $tuple['confidence'],
            'risk' => ($tuple['risk'] ?? null) === null ? null : (float) $tuple['risk'],
            // Older tokens carry no store/external_id: they default to
            // '' here, matching queueStringOf()'s missing-value rule.
            'store' => is_string($tuple['store'] ?? null) ? $tuple['store'] : '',
            'external_id' => is_string($tuple['external_id'] ?? null) ? $tuple['external_id'] : '',
        ];
        $out = [];
        foreach ($rows as $row) {
            if (self::queueCompare($row, $tupleRow) > 0) {
                $out[] = $row;
            }
        }
        return $out;
    }

    // ------------------------------------------------------------------
    // Seam dispatch + production $wpdb implementations.
    // ------------------------------------------------------------------

    private function resolveStage2Config(): array
    {
        $candidate = null;
        if ($this->hasConfigSeam) {
            $candidate = is_callable($this->configSeam) ? ($this->configSeam)() : $this->configSeam;
        } elseif (function_exists('get_option')) {
            $candidate = self::loadConfig();
        }
        $valid = is_array($candidate) ? self::validateConfig($candidate) : null;
        return $valid ?? self::defaultConfig();
    }

    private function resolvePrequalConfig(): array
    {
        $candidate = null;
        if ($this->hasPrequalConfigSeam) {
            $candidate = is_callable($this->prequalConfigSeam) ? ($this->prequalConfigSeam)() : $this->prequalConfigSeam;
        } elseif (function_exists('get_option')) {
            $candidate = CommercialPrequalification::loadConfig();
        }
        $valid = is_array($candidate) ? CommercialPrequalification::validateConfig($candidate) : null;
        return $valid ?? CommercialPrequalification::defaultConfig();
    }

    private function resolveNow(): int
    {
        if ($this->nowSeam !== null) {
            return (int) ($this->nowSeam)();
        }
        return time();
    }

    private function requireWpdb(): object
    {
        if (!is_object($this->wpdb) || !isset($this->wpdb->prefix)) {
            throw new \RuntimeException('Stage-2 store requires a wpdb handle or injected seams.');
        }
        return $this->wpdb;
    }

    private function resultTable(): string
    {
        $db = $this->requireWpdb();
        $table = (string) $db->prefix . self::TABLE_SUFFIX;
        if (preg_match('/\A[A-Za-z0-9_]{1,64}\z/D', $table) !== 1) {
            throw new \RuntimeException('Invalid stage-2 table identifier.');
        }
        return $table;
    }

    private function prequalTable(): string
    {
        $db = $this->requireWpdb();
        $table = (string) $db->prefix . self::PREQUAL_TABLE_SUFFIX;
        if (preg_match('/\A[A-Za-z0-9_]{1,64}\z/D', $table) !== 1) {
            throw new \RuntimeException('Invalid prequalification table identifier.');
        }
        return $table;
    }

    private function catalogTable(): string
    {
        $db = $this->requireWpdb();
        $table = (string) $db->prefix . self::CATALOG_TABLE_SUFFIX;
        if (preg_match('/\A[A-Za-z0-9_]{1,64}\z/D', $table) !== 1) {
            throw new \RuntimeException('Invalid catalog table identifier.');
        }
        return $table;
    }

    private function prodTableExists(string $table): bool
    {
        $db = $this->requireWpdb();
        $exists = $db->get_var($db->prepare('SHOW TABLES LIKE %s', $db->esc_like($table))) === $table;
        if ($db->last_error !== '') {
            throw new \RuntimeException('Stage-2 table check failed.');
        }
        return $exists;
    }

    private function prodResultTableExists(): bool
    {
        return $this->prodTableExists($this->resultTable());
    }

    /** @return list<array> */
    private function callLatestChunk(?string $cursor, int $limit): array
    {
        if ($this->latestChunkSeam !== null) {
            $rows = ($this->latestChunkSeam)($cursor, $limit);
            if (!is_array($rows)) {
                throw new \RuntimeException('Latest-chunk seam must return an array.');
            }
            return array_values($rows);
        }
        return $this->prodLatestChunk($cursor, $limit);
    }

    /**
     * Latest observation timestamp per identity, materialized once per
     * full evaluation pass (reset in computeEvaluations) instead of
     * re-running the GROUP BY for every 500-row batch. Identities are few
     * (~10k) and each entry is two short strings; payloads are never
     * retained here. A mid-run catalog write therefore no longer shifts
     * later chunks: the pass sees one consistent identity snapshot (the
     * chunk ORDER BY is unchanged).
     *
     * @return array<string,string> identity => latest observed_at, sorted by identity
     */
    private function latestIdentitySnapshot(): array
    {
        if ($this->latestIdentitySnapshot !== null) {
            return $this->latestIdentitySnapshot;
        }
        $table = $this->catalogTable();
        if (!$this->prodTableExists($table)) {
            return $this->latestIdentitySnapshot = [];
        }
        $db = $this->requireWpdb();
        $rows = $db->get_results(
            "SELECT identity,MAX(observed_at) AS latest_at FROM `$table` GROUP BY identity ORDER BY identity ASC", ARRAY_A);
        if (!is_array($rows) || $db->last_error !== '') {
            throw new \RuntimeException('Stage-2 catalog read failed.');
        }
        $map = [];
        foreach ($rows as $row) {
            $identity = is_string($row['identity'] ?? null) ? $row['identity'] : '';
            $latestAt = is_string($row['latest_at'] ?? null) ? $row['latest_at'] : '';
            // An empty latest_at is still a real row the legacy CTE returned
            // (observed_at is NOT NULL); only an empty identity is excluded.
            if ($identity !== '') {
                $map[$identity] = $latestAt;
            }
        }
        return $this->latestIdentitySnapshot = $map;
    }

    /**
     * Exact cursor paging over the identity snapshot (SQL order is
     * preserved). strcmp matches the SQL cursor only under binary
     * collation, which is why prodLatestChunk checks it first.
     *
     * @param array<string,string> $snapshot
     * @return array<string,string>
     */
    private static function identityPage(array $snapshot, ?string $cursor, int $limit): array
    {
        $page = [];
        foreach ($snapshot as $identity => $latestAt) {
            $identity = (string) $identity;
            if ($cursor !== null && strcmp($identity, $cursor) <= 0) {
                continue;
            }
            $page[$identity] = $latestAt;
            if (count($page) >= $limit) {
                break;
            }
        }
        return $page;
    }

    /** Binary identity collation keeps PHP strcmp and SQL ORDER BY identical. */
    private function latestSnapshotUsable(string $table): bool
    {
        if ($this->latestSnapshotUsable !== null) {
            return $this->latestSnapshotUsable;
        }
        $db = $this->requireWpdb();
        $column = $db->get_row("SHOW FULL COLUMNS FROM `$table` LIKE 'identity'", ARRAY_A);
        if (!is_array($column) || $db->last_error !== '') {
            throw new \RuntimeException('Stage-2 catalog read failed.');
        }
        $collation = strtolower((string) ($column['Collation'] ?? ''));
        return $this->latestSnapshotUsable = str_ends_with($collation, '_bin');
    }

    /** Legacy live CTE, kept for non-binary legacy catalog collations. */
    private function legacyLatestChunk(?string $cursor, int $limit): array
    {
        $table = $this->catalogTable();
        $db = $this->requireWpdb();
        $sql = "WITH latest AS (
                SELECT t.identity,t.observed_at,t.digest,t.payload FROM `$table` t
                JOIN (SELECT identity,MAX(observed_at) latest_at FROM `$table` GROUP BY identity) l
                ON l.identity=t.identity AND l.latest_at=t.observed_at
            ) SELECT identity,observed_at,digest,payload FROM latest WHERE identity > %s ORDER BY identity ASC LIMIT %d";
        $rows = $db->get_results($db->prepare($sql, $cursor ?? '', $limit), ARRAY_A);
        if (!is_array($rows) || $db->last_error !== '') {
            throw new \RuntimeException('Stage-2 catalog read failed.');
        }
        return $rows;
    }

    private function prodLatestChunk(?string $cursor, int $limit): array
    {
        $table = $this->catalogTable();
        if (!$this->prodTableExists($table)) {
            return [];
        }
        if (!$this->latestSnapshotUsable($table)) {
            return $this->legacyLatestChunk($cursor, $limit);
        }
        $ids = self::identityPage($this->latestIdentitySnapshot(), $cursor, $limit);
        if ($ids === []) {
            return [];
        }
        $table = $this->catalogTable();
        $db = $this->requireWpdb();
        $clauses = [];
        $args = [];
        foreach ($ids as $identity => $latestAt) {
            $clauses[] = '(identity = %s AND observed_at = %s)';
            $args[] = $identity;
            $args[] = $latestAt;
        }
        // No LIMIT: every row of a selected identity travels in the same
        // chunk, so a duplicated latest observation is returned (and
        // counted as an anomaly by the caller) instead of being silently
        // split away by the identity cursor.
        $rows = $db->get_results(
            $db->prepare(
                "SELECT identity,observed_at,digest,payload FROM `$table` WHERE " . implode(' OR ', $clauses) . ' ORDER BY identity ASC',
                ...$args),
            ARRAY_A);
        if (!is_array($rows) || $db->last_error !== '') {
            throw new \RuntimeException('Stage-2 catalog read failed.');
        }
        return $rows;
    }

    /** @return list<array> */
    private function callAptoRows(string $rulesVersion): array
    {
        if ($this->aptoRowsSeam !== null) {
            $rows = ($this->aptoRowsSeam)($rulesVersion);
            if (!is_array($rows)) {
                throw new \RuntimeException('Apto-rows seam must return an array.');
            }
            return array_values($rows);
        }
        return $this->prodAptoRows($rulesVersion);
    }

    private function prodAptoRows(string $rulesVersion): array
    {
        $table = $this->prequalTable();
        if (!$this->prodTableExists($table)) {
            return [];
        }
        $db = $this->requireWpdb();
        $rows = $db->get_results($db->prepare(
            "SELECT identity,observed_at,digest,config_sha256,status,rules_version,record_payload "
            . "FROM `$table` WHERE status = 'apto' AND rules_version = %s ORDER BY identity ASC",
            $rulesVersion), ARRAY_A);
        if (!is_array($rows) || $db->last_error !== '') {
            throw new \RuntimeException('Stage-2 prequalification apto read failed.');
        }
        return $rows;
    }

    /** @return array<string,array> */
    private function callLoadExisting(array $identities): array
    {
        if ($identities === []) {
            return [];
        }
        if ($this->loadExistingSeam !== null) {
            $map = ($this->loadExistingSeam)($identities);
            if (!is_array($map)) {
                throw new \RuntimeException('Load-existing seam must return an array map.');
            }
            return $map;
        }
        return $this->prodLoadExisting($identities);
    }

    private function prodLoadExisting(array $identities): array
    {
        $table = $this->resultTable();
        if (!$this->prodResultTableExists()) {
            return [];
        }
        $db = $this->requireWpdb();
        $placeholders = implode(',', array_fill(0, count($identities), '%s'));
        // The computed-value columns are selected so matchesExisting()
        // can compare BOS indexes / layer / gates / profitability (the
        // clock-aware skip key) on the production path too.
        $rows = $db->get_results($db->prepare(
            "SELECT identity,prequal_evaluation_id,prequal_config_sha256,population_sha256,stage2_config_sha256,bos_version,opportunity,confidence,risk,pareto_layer,gates,profitability,evaluated_at "
            . "FROM `$table` WHERE identity IN ($placeholders)",
            ...$identities), ARRAY_A);
        if (!is_array($rows) || $db->last_error !== '') {
            throw new \RuntimeException('Stage-2 existing-result read failed.');
        }
        $map = [];
        foreach ($rows as $row) {
            $map[(string) $row['identity']] = $row;
        }
        return $map;
    }

    private function callUpsert(array $rows): void
    {
        if ($this->upsertSeam !== null) {
            ($this->upsertSeam)($rows);
            return;
        }
        $this->prodUpsert($rows);
    }

    /**
     * Production upsert, chunked per INSERT statement by both row
     * count (at most 100 rows) and approximate payload bytes (flush
     * when the accumulated record_payload length would exceed
     * 512 KiB; a single oversized row still goes out alone) to bound
     * statement size (packet/placeholder limits) for full runs.
     * Uses the VALUES() update syntax for MariaDB compatibility; the
     * identity primary key is excluded from the update list. On
     * failure the thrown RuntimeException surfaces that chunk's
     * sanitized last error (control characters stripped, capped at
     * 300 characters, 'unknown' when empty) so operators can
     * discriminate write failures.
     */
    private function prodUpsert(array $rows): void
    {
        $chunkRows = [];
        $chunkBytes = 0;
        foreach ($rows as $row) {
            $payloadBytes = strlen((string) ($row['record_payload'] ?? ''));
            if ($chunkRows !== [] && (count($chunkRows) >= 100 || $chunkBytes + $payloadBytes > 524288)) {
                $this->prodUpsertChunk($chunkRows);
                $chunkRows = [];
                $chunkBytes = 0;
            }
            $chunkRows[] = $row;
            $chunkBytes += $payloadBytes;
        }
        if ($chunkRows !== []) {
            $this->prodUpsertChunk($chunkRows);
        }
    }

    private function prodUpsertChunk(array $chunkRows): void
    {
        $db = $this->requireWpdb();
        $table = $this->resultTable();
        $columns = self::COLUMNS;
        $updates = implode(',', array_map(
            static fn(string $c): string => "`$c`=VALUES(`$c`)", array_slice($columns, 1)));
        $valueRows = [];
        $args = [];
        foreach ($chunkRows as $row) {
            $cells = [];
            foreach ($columns as $column) {
                $value = $row[$column] ?? null;
                if ($value === null) {
                    $cells[] = 'NULL';
                } elseif ($column === 'pareto_layer' || $column === 'evaluated_at') {
                    $cells[] = '%d';
                    $args[] = (int) $value;
                } elseif ($column === 'opportunity' || $column === 'confidence' || $column === 'risk') {
                    $cells[] = '%s';
                    $args[] = self::decimalString($value) ?? '';
                } else {
                    $cells[] = '%s';
                    $args[] = (string) $value;
                }
            }
            $valueRows[] = '(' . implode(',', $cells) . ')';
        }
        $sql = "INSERT INTO `$table` (`" . implode('`,`', $columns) . '`) VALUES '
            . implode(',', $valueRows) . " ON DUPLICATE KEY UPDATE $updates";
        if ($args === []) {
            $result = $db->query($sql);
        } else {
            $result = $db->query($db->prepare($sql, ...$args));
        }
        if ($result === false || $db->last_error !== '') {
            throw new \RuntimeException(
                'Stage-2 result write failed: ' . self::sanitizedDbError($db));
        }
    }

    private static function sanitizedDbError(object $db): string
    {
        $detail = self::truncate(
            (string) preg_replace('/[\x00-\x1F\x7F]/', '', (string) ($db->last_error ?? '')), 300);
        return $detail === '' ? 'unknown' : $detail;
    }

    /**
     * Snapshot prune dispatch: the seam (tests) deletes every stored
     * row outside $keepIdentities; production falls back to
     * prodDeleteStale(). Any failure propagates so runAll() throws
     * before the checkpoint is saved.
     */
    private function callDeleteStale(array $keepIdentities): void
    {
        if ($this->deleteStaleSeam !== null) {
            ($this->deleteStaleSeam)($keepIdentities);
            return;
        }
        $this->prodDeleteStale($keepIdentities);
    }

    /**
     * Production snapshot prune: reads only the stored identity list,
     * computes the complement of $keepIdentities, and deletes it in
     * chunks of 500 identities per DELETE ... WHERE identity IN (...).
     * An empty keep set deletes every row. A missing result table is
     * a no-op (there is nothing stored to prune).
     */
    private function prodDeleteStale(array $keepIdentities): void
    {
        $table = $this->resultTable();
        if (!$this->prodResultTableExists()) {
            return;
        }
        $db = $this->requireWpdb();
        if ($keepIdentities === []) {
            $result = $db->query("DELETE FROM `$table`");
            if ($result === false || $db->last_error !== '') {
                throw new \RuntimeException(
                    'Stage-2 stale-result delete failed: ' . self::sanitizedDbError($db));
            }
            return;
        }
        $rows = $db->get_results("SELECT identity FROM `$table`", ARRAY_A);
        if (!is_array($rows) || $db->last_error !== '') {
            throw new \RuntimeException('Stage-2 stale-result read failed.');
        }
        $keepSet = [];
        foreach ($keepIdentities as $identity) {
            if (is_string($identity)) {
                $keepSet[$identity] = true;
            }
        }
        $stale = [];
        foreach ($rows as $row) {
            $identity = is_array($row) ? ($row['identity'] ?? null) : null;
            if (is_string($identity) && $identity !== '' && !isset($keepSet[$identity])) {
                $stale[] = $identity;
            }
        }
        foreach (array_chunk($stale, 500) as $chunkIdentities) {
            $placeholders = implode(',', array_fill(0, count($chunkIdentities), '%s'));
            $result = $db->query($db->prepare(
                "DELETE FROM `$table` WHERE identity IN ($placeholders)", ...$chunkIdentities));
            if ($result === false || $db->last_error !== '') {
                throw new \RuntimeException(
                    'Stage-2 stale-result delete failed: ' . self::sanitizedDbError($db));
            }
        }
    }

    /** @return list<array> */
    private function seamResultRows(): array
    {
        $rows = ($this->resultRowsSeam)();
        if (!is_array($rows)) {
            throw new \RuntimeException('Result-rows seam must return an array.');
        }
        $out = [];
        foreach ($rows as $row) {
            if (is_array($row)) {
                $out[] = $row;
            }
        }
        return $out;
    }

    // No checkpoint load path exists: the checkpoint is written as a
    // completion record only and is never read back (runAll always
    // recomputes the full pass; see the class docblock).

    private function saveCheckpoint(array $checkpoint): void
    {
        if ($this->checkpointSaveSeam !== null) {
            if (($this->checkpointSaveSeam)($checkpoint) === false) {
                throw new \RuntimeException('Stage-2 checkpoint save failed.');
            }
            return;
        }
        if (!$this->prodSaveCheckpoint($checkpoint)) {
            throw new \RuntimeException('Stage-2 checkpoint save failed.');
        }
    }

    private function prodSaveCheckpoint(array $checkpoint): bool
    {
        if (!function_exists('update_option') || !function_exists('get_option')) {
            return false;
        }
        try {
            $json = json_encode($checkpoint, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
            if (!is_string($json)) {
                return false;
            }
            update_option(self::CHECKPOINT_OPTION, $json, false);
            return get_option(self::CHECKPOINT_OPTION) === $json;
        } catch (\Throwable) {
            return false;
        }
    }

    private static function normalizeResultRow(array $row): array
    {
        $out = [];
        foreach (self::COLUMNS as $column) {
            $value = $row[$column] ?? null;
            if ($column === 'evaluated_at') {
                $out[$column] = (int) ($value ?? 0);
            } elseif ($column === 'pareto_layer') {
                $out[$column] = ($value === null || $value === '') ? null : (int) $value;
            } elseif ($column === 'opportunity' || $column === 'confidence' || $column === 'risk') {
                $out[$column] = ($value === null || $value === '' || !is_numeric($value)) ? null : (float) $value;
            } elseif ($column === 'gates' || $column === 'profitability' || $column === 'record_payload') {
                if (is_array($value)) {
                    $out[$column] = (string) (json_encode($value, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) ?: '');
                } elseif ($value === null || is_string($value)) {
                    $out[$column] = $value;
                } elseif (is_int($value)) {
                    $out[$column] = (string) $value;
                } else {
                    $out[$column] = null;
                }
            } elseif ($value === null || is_string($value)) {
                $out[$column] = $value;
            } elseif (is_int($value)) {
                $out[$column] = (string) $value;
            } else {
                $out[$column] = null;
            }
        }
        return $out;
    }

    private static function exactKeys(array $value, array $expected): bool
    {
        $keys = array_keys($value);
        sort($keys, SORT_STRING);
        $want = $expected;
        sort($want, SORT_STRING);
        return $keys === $want;
    }

    private static function canonicalJson(mixed $value): string
    {
        $json = json_encode(self::canonicalize($value), JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
        return is_string($json) ? $json : '';
    }

    private static function canonicalize(mixed $value): mixed
    {
        if (!is_array($value)) {
            return $value;
        }
        if (array_is_list($value)) {
            return array_map(static fn(mixed $item): mixed => self::canonicalize($item), $value);
        }
        ksort($value, SORT_STRING);
        foreach ($value as $key => $item) {
            $value[$key] = self::canonicalize($item);
        }
        return $value;
    }

    private static function lower(string $value): string
    {
        return function_exists('mb_strtolower') ? mb_strtolower($value, 'UTF-8') : strtolower($value);
    }

    private static function truncate(string $value, int $length): string
    {
        if (function_exists('mb_substr')) {
            return mb_substr($value, 0, $length, 'UTF-8');
        }
        return substr($value, 0, $length);
    }
}
