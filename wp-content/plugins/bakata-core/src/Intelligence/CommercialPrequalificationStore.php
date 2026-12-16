<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * Persistence and batch evaluation for CommercialPrequalification (v1).
 *
 * Own table `{prefix}bakata_prequal_result_v1` (install() is the only DDL
 * path: manage_options-gated, CREATE TABLE IF NOT EXISTS, then InnoDB /
 * column / index verification that fails closed on an incompatible
 * pre-existing schema, precedent ReceiptLedger::install +
 * VisibleCatalogPanel::persist lazy-create idiom).
 *
 * Seam design (constructor second argument, interface-array style):
 *   new CommercialPrequalificationStore($wpdbOrNull, [
 *     'latestChunk'     => callable(?string $cursor, int $limit): list<array>,
 *     'loadExisting'    => callable(list<string> $identities): array<string,array>,
 *     'upsert'          => callable(list<array> $dbRows): void,
 *     'checkpointLoad'  => callable(): ?array,
 *     'checkpointSave'  => callable(array $checkpoint): bool,
 *     'duplicateCounts' => callable(list<array> $chunkRows): array<string,int>,
 *     'resultRows'      => callable(): list<array>, // aggregates/getResult/listByStatus
 *     'config'          => array|callable|null,     // candidate config seam
 *     'now'             => callable(): int,
 *   ])
 * Any seam omitted falls back to the $wpdb production implementation
 * (config: CommercialPrequalification::loadConfig() ?? defaultConfig();
 * now: time()). Tests inject all seams with in-memory fakes and no WP DB.
 * Unknown seam keys are rejected so a typo cannot silently hit production.
 *
 * Latest-row reads use the CTE idiom from VisibleCatalogPanel /
 * bk_catalog_stats.php: JOIN on MAX(observed_at) per identity, keyset
 * cursor on identity. A row whose sha256(payload) !== digest, or whose
 * existing result shares observed_at with a different digest, is an
 * anomaly: skipped and counted, never overwritten blindly. Rows matching
 * an existing result on (observed_at, digest, rules_version,
 * config_sha256) are skipped untouched; only changed rows are upserted
 * (INSERT ... ON DUPLICATE KEY UPDATE). The checkpoint
 * (option bakata_prequal_checkpoint_v1, autoload=false, readback-verified)
 * is saved only AFTER a successful batch/upsert; a finished run stores
 * cursor=null/done=true so the next runAll rescans and skips unchanged
 * rows instead of stalling past the cursor. A checkpoint tied to a
 * different config_sha256/rules_version is ignored (restart from null).
 * Chunks within a batch commit sequentially: if a later chunk fails,
 * earlier chunks stay written while the checkpoint is not advanced, so
 * replay remains idempotent. Callers must invoke install() before
 * runBatch()/runAll() (every in-repo entry point does); the evaluators
 * themselves do not enforce it.
 *
 * commercial_authorized stays false in every stored engine record; this
 * store publishes no products, sends no orders and calls no provider.
 */
final class CommercialPrequalificationStore
{
    public const TABLE_SUFFIX = 'bakata_prequal_result_v1';
    public const CATALOG_TABLE_SUFFIX = 'bakata_visible_catalog';
    public const CHECKPOINT_OPTION = 'bakata_prequal_checkpoint_v1';
    public const CHECKPOINT_SCHEMA = 'bakata-prequal-checkpoint-v1';
    public const AJAX_ACTION = 'bakata_prequal_batch';
    public const ADMIN_POST_ACTION = 'bakata_prequal_save_rules';
    public const NONCE_ACTION = 'bakata_prequal_save_rules';
    public const STATUSES = ['apto', 'en_observacion', 'descartado_temporal'];

    private const COLUMNS = [
        'identity', 'observed_at', 'digest', 'config_sha256', 'status', 'reasons',
        'primary_reason', 'category', 'category_key', 'provider_key', 'rules_version',
        'evaluated_at', 'record_payload',
    ];
    private const INDEXES = [
        'PRIMARY' => ['identity'],
        'status_rules_evaluated' => ['status', 'rules_version', 'evaluated_at'],
        'status_category' => ['status', 'category_key'],
        'status_provider' => ['status', 'provider_key'],
        'status_primary_reason' => ['status', 'primary_reason'],
    ];
    private const SEAM_KEYS = [
        'latestChunk', 'loadExisting', 'upsert', 'checkpointLoad', 'checkpointSave',
        'duplicateCounts', 'resultRows', 'config', 'now',
    ];

    private readonly mixed $wpdb;
    private readonly ?\Closure $latestChunkSeam;
    private readonly ?\Closure $loadExistingSeam;
    private readonly ?\Closure $upsertSeam;
    private readonly ?\Closure $checkpointLoadSeam;
    private readonly ?\Closure $checkpointSaveSeam;
    private readonly ?\Closure $duplicateCountsSeam;
    private readonly ?\Closure $resultRowsSeam;
    private readonly mixed $configSeam;
    private readonly bool $hasConfigSeam;
    private readonly ?\Closure $nowSeam;

    /**
     * @param mixed $wpdb WPDB handle for production defaults, or null when
     *                    every seam used by the called method is injected.
     * @param array<string,mixed> $seams See class docblock.
     */
    public function __construct(mixed $wpdb = null, array $seams = [])
    {
        foreach (array_keys($seams) as $key) {
            if (!in_array($key, self::SEAM_KEYS, true)) {
                throw new \InvalidArgumentException('Unknown prequalification seam: ' . $key);
            }
        }
        $this->wpdb = $wpdb;
        $this->latestChunkSeam = self::seamClosure($seams, 'latestChunk');
        $this->loadExistingSeam = self::seamClosure($seams, 'loadExisting');
        $this->upsertSeam = self::seamClosure($seams, 'upsert');
        $this->checkpointLoadSeam = self::seamClosure($seams, 'checkpointLoad');
        $this->checkpointSaveSeam = self::seamClosure($seams, 'checkpointSave');
        $this->duplicateCountsSeam = self::seamClosure($seams, 'duplicateCounts');
        $this->resultRowsSeam = self::seamClosure($seams, 'resultRows');
        $this->nowSeam = self::seamClosure($seams, 'now');
        $this->hasConfigSeam = array_key_exists('config', $seams);
        $this->configSeam = $seams['config'] ?? null;
    }

    private static function seamClosure(array $seams, string $key): ?\Closure
    {
        if (!array_key_exists($key, $seams) || $seams[$key] === null) {
            return null;
        }
        if (!is_callable($seams[$key])) {
            throw new \InvalidArgumentException('Prequalification seam must be callable: ' . $key);
        }
        return \Closure::fromCallable($seams[$key]);
    }

    // ------------------------------------------------------------------
    // Registration: WP-CLI, admin-ajax batch, admin-post config save.
    // ------------------------------------------------------------------

    public static function register(): void
    {
        add_action('wp_ajax_' . self::AJAX_ACTION, [self::class, 'ajaxBatch']);
        add_action('admin_post_' . self::ADMIN_POST_ACTION, [self::class, 'saveRulesAdminPost']);

        // Precedent MercadoPagoWebhookRuntime WP_CLI gate. CLI-only: the
        // WP-CLI user context (--user=<manage_options user>) is the
        // capability boundary; install() re-checks manage_options.
        //   wp bakata-prequal eval [--batch=500] [--full] [--simulate]
        // Without --simulate this runs runAll() to completion (resuming
        // from the checkpoint unless --full resets the cursor) after
        // install(); --batch is the per-batch keyset page size.
        // --simulate runs simulateCandidate() over the current config and
        // writes no result rows and no checkpoint.
        if (defined('WP_CLI') && WP_CLI && class_exists('\\WP_CLI')) {
            \WP_CLI::add_command(
                'bakata-prequal eval',
                static function (array $args, array $assocArgs): void {
                    if ($args !== []) {
                        \WP_CLI::error('This command does not accept arguments.');
                    }
                    foreach (array_keys($assocArgs) as $key) {
                        if (!in_array($key, ['batch', 'full', 'simulate'], true)) {
                            \WP_CLI::error('Unknown flag: --' . $key);
                        }
                    }
                    $batch = 500;
                    if (array_key_exists('batch', $assocArgs)) {
                        $raw = $assocArgs['batch'];
                        if (!is_string($raw) && !is_int($raw) || preg_match('/\A[0-9]+\z/D', (string) $raw) !== 1
                            || (int) $raw < 1 || (int) $raw > 1000) {
                            \WP_CLI::error('Invalid --batch value.');
                        }
                        $batch = (int) $raw;
                    }
                    $full = array_key_exists('full', $assocArgs);
                    $simulate = array_key_exists('simulate', $assocArgs);
                    if (($full && $assocArgs['full'] !== true) || ($simulate && $assocArgs['simulate'] !== true)) {
                        \WP_CLI::error('Flags --full and --simulate do not accept values.');
                    }
                    if (!function_exists('current_user_can') || !current_user_can('manage_options')) {
                        \WP_CLI::error('Commercial prequalification requires manage_options (use --user=<administrator>).');
                    }
                    global $wpdb;
                    if (!isset($wpdb) || !$wpdb instanceof \wpdb) {
                        \WP_CLI::error('WordPress database connection unavailable.');
                    }
                    $store = new CommercialPrequalificationStore($wpdb);
                    try {
                        if ($simulate) {
                            $config = CommercialPrequalification::loadConfig() ?? CommercialPrequalification::defaultConfig();
                            $summary = $store->simulateCandidate($config, time());
                            \WP_CLI::log((string) json_encode($summary, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES));
                            \WP_CLI::success('Commercial prequalification simulation completed; no rows were written.');
                        } else {
                            $store->install();
                            $summary = $store->runAll($batch, $full);
                            \WP_CLI::log((string) json_encode($summary, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES));
                            \WP_CLI::success('Commercial prequalification evaluation completed.');
                        }
                    } catch (\Throwable $e) {
                        $message = (string) preg_replace('/[\x00-\x1F\x7F]/', '', $e->getMessage());
                        if (strlen($message) > 300) {
                            $message = substr($message, 0, 300);
                        }
                        \WP_CLI::error('Commercial prequalification evaluation failed: ' . get_class($e) . ': ' . $message);
                    }
                },
            );
        }
    }

    /**
     * One bounded batch per request. Mirrors VisibleCatalogPanel::save
     * (capability, POST, check_ajax_referer nonce field, wp_send_json_*)
     * plus the SessionCatalogPilot GET_LOCK(...,0) skip-if-busy pattern,
     * adapted as wp_send_json_error(['busy' => true], 409).
     */
    public static function ajaxBatch(): void
    {
        if (!function_exists('current_user_can') || !current_user_can('manage_options')) wp_send_json_error([], 403);
        if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') wp_send_json_error([], 405);
        if (!check_ajax_referer(self::AJAX_ACTION, 'nonce', false)) wp_send_json_error([], 403);
        $batchRaw = $_POST['batch'] ?? '500';
        if ((!is_string($batchRaw) && !is_int($batchRaw)) || preg_match('/\A[0-9]+\z/D', (string) $batchRaw) !== 1
            || (int) $batchRaw < 1 || (int) $batchRaw > 1000) wp_send_json_error([], 400);
        $full = isset($_POST['full']) && in_array($_POST['full'], ['1', 'true', 1, true], true);
        global $wpdb;
        if (!isset($wpdb) || !is_object($wpdb)) wp_send_json_error([], 503);

        $lock = 'bk_prequal_' . substr(hash('sha256', (defined('DB_NAME') ? DB_NAME : '') . ':' . $wpdb->prefix . self::TABLE_SUFFIX), 0, 48);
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
                $store = new CommercialPrequalificationStore($wpdb);
                $store->install();
                $result = $store->runBatch((int) $batchRaw, $full);
            }
        } catch (\Throwable) {
            $error = true;
        } finally {
            if ($locked) $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)', $lock));
            if (method_exists($wpdb, 'suppress_errors')) $wpdb->suppress_errors($prior);
        }
        if ($busy) wp_send_json_error(['busy' => true], 409);
        if ($error || $result === null) wp_send_json_error([], 503);
        wp_send_json_success($result);
    }

    /**
     * Minimal config write path (patterned on the VisibleCatalogPanel
     * census admin-post handlers): manage_options + nonce, JSON `config`
     * POST field, engine validation, then redirect with bk_prequal_notice.
     * The Phase-4 UI owns the form; nonce/capability enforcement lives here.
     */
    public static function saveRulesAdminPost(): void
    {
        if (!function_exists('current_user_can') || !current_user_can('manage_options')
            || (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST')) {
            wp_die('Acceso no autorizado.', '', ['response' => 403]);
        }
        check_admin_referer(self::NONCE_ACTION);
        $ok = false;
        $raw = $_POST['config'] ?? null;
        if (is_string($raw) && strlen($raw) <= 8192 && function_exists('wp_unslash')) {
            $decoded = json_decode(wp_unslash($raw), true, 12);
            if (is_array($decoded)) {
                $ok = (new CommercialPrequalificationStore($GLOBALS['wpdb'] ?? null))->saveConfig($decoded);
            }
        }
        $target = function_exists('wp_get_referer') ? wp_get_referer() : false;
        if (!is_string($target) || $target === '') {
            $target = admin_url('admin.php?page=bakata-visible-catalog');
        }
        wp_safe_redirect(add_query_arg('bk_prequal_notice', $ok ? 'saved' : 'invalid', $target), 303);
        exit;
    }

    // ------------------------------------------------------------------
    // Schema: pure SQL factory (testable without a DB) + gated install.
    // ------------------------------------------------------------------

    /**
     * Pure DDL factory. The table default is pinned explicitly to
     * utf8mb4 / utf8mb4_unicode_ci on every call: depending on the
     * $wpdb-supplied collate (which follows DB_CHARSET, e.g. ascii on
     * legacy installs) produced the mixed-charset table that mangled
     * UTF-8 writes. Hash columns additionally carry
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
            throw new \InvalidArgumentException('Invalid prequalification table identifier.');
        }
        return "CREATE TABLE IF NOT EXISTS `$table` ("
            . "identity CHAR(64) COLLATE utf8mb4_bin NOT NULL, "
            . "observed_at CHAR(24) COLLATE utf8mb4_bin NOT NULL, "
            . "digest CHAR(64) COLLATE utf8mb4_bin NOT NULL, "
            . "config_sha256 CHAR(64) COLLATE utf8mb4_bin NOT NULL, "
            . "status VARCHAR(24) NOT NULL, "
            . "reasons JSON NOT NULL, "
            . "primary_reason VARCHAR(32) NULL, "
            . "category VARCHAR(512) NULL, "
            . "category_key CHAR(64) COLLATE utf8mb4_bin NULL, "
            . "provider_key VARCHAR(64) NULL, "
            . "rules_version VARCHAR(32) NOT NULL, "
            . "evaluated_at BIGINT UNSIGNED NOT NULL, "
            . "record_payload LONGTEXT NOT NULL, "
            . "PRIMARY KEY (identity), "
            . "KEY status_rules_evaluated (status, rules_version, evaluated_at), "
            . "KEY status_category (status, category_key), "
            . "KEY status_provider (status, provider_key), "
            . "KEY status_primary_reason (status, primary_reason)"
            . ") ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci";
    }

    /**
     * Expected information_schema column definitions for verification v2:
     * COLUMN_TYPE (lowercase), IS_NULLABLE, CHARACTER_SET_NAME,
     * COLLATION_NAME. `reasons` is special-cased (see install()): MySQL
     * reports a JSON type, MariaDB reports longtext + a json_valid()
     * CHECK, so its COLUMN_TYPE/DATA_TYPE are validated separately.
     * evaluated_at is numeric (no charset/collation); its display
     * width varies by engine/version and is not pinned.
     *
     * @return array<string,array{0:string,1:string,2:?string,3:?string}>
     */
    private const EXPECTED_COLUMNS = [
        'identity' => ['char(64)', 'NO', 'utf8mb4', 'utf8mb4_bin'],
        'observed_at' => ['char(24)', 'NO', 'utf8mb4', 'utf8mb4_bin'],
        'digest' => ['char(64)', 'NO', 'utf8mb4', 'utf8mb4_bin'],
        'config_sha256' => ['char(64)', 'NO', 'utf8mb4', 'utf8mb4_bin'],
        'status' => ['varchar(24)', 'NO', 'utf8mb4', 'utf8mb4_unicode_ci'],
        'reasons' => ['', 'NO', 'utf8mb4', 'utf8mb4_bin'],
        'primary_reason' => ['varchar(32)', 'YES', 'utf8mb4', 'utf8mb4_unicode_ci'],
        'category' => ['varchar(512)', 'YES', 'utf8mb4', 'utf8mb4_unicode_ci'],
        'category_key' => ['char(64)', 'YES', 'utf8mb4', 'utf8mb4_bin'],
        'provider_key' => ['varchar(64)', 'YES', 'utf8mb4', 'utf8mb4_unicode_ci'],
        'rules_version' => ['varchar(32)', 'NO', 'utf8mb4', 'utf8mb4_unicode_ci'],
        'evaluated_at' => ['bigint unsigned', 'NO', null, null],
        'record_payload' => ['longtext', 'NO', 'utf8mb4', 'utf8mb4_unicode_ci'],
    ];

    /**
     * Capability-gated DDL; fails closed on incompatible pre-existing schema.
     *
     * The runtime user needs no CREATE privilege when the table has been
     * pre-created by a DBA with schemaSql(): an existing table skips CREATE
     * entirely and proceeds directly to verification. CREATE is attempted
     * only when the table is absent (privileged contexts), and always uses
     * the pinned utf8mb4 suffix (the $charsetCollate parameter of
     * schemaSql() is deprecated/ignored; install() passes none).
     *
     * Verification v2 (fail-closed, distinct messages):
     *  - metadata query failure (no result + $db->last_error, or a null
     *    result) => 'Prequalification schema metadata read failed.',
     *    never conflated with an incompatible schema;
     *  - engine / column names+order / index columns, uniqueness
     *    (Non_unique) or prefix lengths (Sub_part must be null) =>
     *    'Incompatible prequalification schema.';
     *  - COLUMN_TYPE / IS_NULLABLE mismatch =>
     *    'Incompatible prequalification schema: column definition mismatch.';
     *  - CHARACTER_SET_NAME / COLLATION_NAME mismatch =>
     *    'Incompatible prequalification schema: charset mismatch.';
     *  - reasons JSON definition mismatch =>
     *    'Incompatible prequalification schema: reasons JSON definition mismatch.'
     *    MariaDB represents JSON as LONGTEXT (utf8mb4_bin) plus a
     *    json_valid(`reasons`) CHECK, verified through SHOW CREATE TABLE;
     *    MySQL reports the json type directly in information_schema.
     *
     * By design a legacy mixed-charset table (created with a
     * $wpdb-supplied ascii default before the utf8mb4 pin) now FAILS
     * verification with the charset-mismatch message. Migrating such a
     * table to homogeneous utf8mb4 is a separate DBA/A2 operation;
     * install() must not silently accept it.
     */
    public function install(): void
    {
        if (!function_exists('current_user_can') || !current_user_can('manage_options')) {
            throw new \RuntimeException('Prequalification schema setup requires administrator capability.');
        }
        $db = $this->requireWpdb();
        $table = $this->resultTable();
        $exists = method_exists($db, 'get_var') && method_exists($db, 'prepare') && method_exists($db, 'esc_like')
            && $db->get_var($db->prepare('SHOW TABLES LIKE %s', $db->esc_like($table))) === $table;
        if ((string) ($db->last_error ?? '') !== '') {
            throw new \RuntimeException('Prequalification schema metadata read failed.');
        }
        if (!$exists && $db->query(self::schemaSql($table)) === false) {
            throw new \RuntimeException('Prequalification schema setup failed.');
        }
        $status = $db->get_row($db->prepare('SHOW TABLE STATUS WHERE Name = %s', $table), ARRAY_A);
        if (!is_array($status)) {
            throw new \RuntimeException(((string) ($db->last_error ?? '')) !== ''
                ? 'Prequalification schema metadata read failed.'
                : 'Incompatible prequalification schema.');
        }
        if (strcasecmp((string) ($status['Engine'] ?? ''), 'InnoDB') !== 0) {
            throw new \RuntimeException('Incompatible prequalification schema.');
        }
        $columns = $db->get_results("SHOW COLUMNS FROM `$table`", ARRAY_A);
        if (!is_array($columns) || (string) ($db->last_error ?? '') !== '') {
            // Real wpdb returns [] with last_error set on failure; that is
            // a metadata read failure, not evidence of an incompatible schema.
            throw new \RuntimeException('Prequalification schema metadata read failed.');
        }
        $fields = array_map(static fn($row): string => (string) ($row['Field'] ?? ''), $columns);
        if ($fields !== self::COLUMNS) {
            throw new \RuntimeException('Incompatible prequalification schema.');
        }
        $this->verifyColumnDefinitions($db, $table);
        $indexRows = $db->get_results("SHOW INDEX FROM `$table`", ARRAY_A);
        if (!is_array($indexRows) || (string) ($db->last_error ?? '') !== '') {
            throw new \RuntimeException('Prequalification schema metadata read failed.');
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
                throw new \RuntimeException('Incompatible prequalification schema.');
            }
            $expectedNonUnique = $name === 'PRIMARY' ? 0 : 1;
            foreach ($grouped[$name] as $entry) {
                if ($entry[2] !== $expectedNonUnique || $entry[3] !== null) {
                    throw new \RuntimeException('Incompatible prequalification schema.');
                }
            }
        }
        // Unexpected UNIQUE indexes are rejected: prodUpsert relies on
        // ON DUPLICATE KEY UPDATE firing on the identity primary key, and
        // an accidental extra unique key could update another identity's
        // row (identity is excluded from the update list). Extra
        // non-unique indexes remain tolerated.
        foreach ($grouped as $name => $entries) {
            if (!isset(self::INDEXES[$name]) && ($entries[0][2] ?? -1) === 0) {
                throw new \RuntimeException('Incompatible prequalification schema: unexpected unique index.');
            }
        }
    }

    /**
     * information_schema.COLUMNS comparison + SHOW CREATE TABLE check
     * for the MariaDB JSON representation of `reasons`. MariaDB 11.x is
     * the supported target; the native-`json` type branch below is
     * retained for MySQL portability but is unverified there (this
     * repo runs MariaDB only).
     */
    private function verifyColumnDefinitions(object $db, string $table): void
    {
        $rows = $db->get_results($db->prepare(
            'SELECT COLUMN_NAME, ORDINAL_POSITION, COLUMN_TYPE, DATA_TYPE, IS_NULLABLE, '
            . 'CHARACTER_SET_NAME, COLLATION_NAME FROM information_schema.COLUMNS '
            . 'WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s ORDER BY ORDINAL_POSITION ASC',
            $table), ARRAY_A);
        if (!is_array($rows) || (string) ($db->last_error ?? '') !== '') {
            throw new \RuntimeException('Prequalification schema metadata read failed.');
        }
        $names = array_map(static fn($row): string => (string) ($row['COLUMN_NAME'] ?? ''), $rows);
        if ($names !== self::COLUMNS) {
            throw new \RuntimeException('Incompatible prequalification schema.');
        }
        $reasonsIsLongtext = false;
        foreach ($rows as $row) {
            $name = (string) ($row['COLUMN_NAME'] ?? '');
            [$type, $nullable, $charset, $collation] = self::EXPECTED_COLUMNS[$name];
            $actualType = strtolower((string) ($row['COLUMN_TYPE'] ?? ''));
            $actualDataType = strtolower((string) ($row['DATA_TYPE'] ?? ''));
            if ($name === 'reasons' && ($actualType === 'json' || $actualDataType === 'json')) {
                // Native JSON type (MySQL): charset/collation are reported
                // null there, so accept before the charset comparison.
                continue;
            }
            $columnDefault = $row['COLUMN_DEFAULT'] ?? null;
            // MariaDB reports the implicit default of nullable numeric
            // columns as the string 'NULL' (not SQL NULL); normalize it.
            if ((string) ($row['EXTRA'] ?? '') !== ''
                || ($columnDefault !== null && strcasecmp((string) $columnDefault, 'NULL') !== 0)) {
                throw new \RuntimeException('Incompatible prequalification schema: column definition mismatch.');
            }
            $actualCharset = ($row['CHARACTER_SET_NAME'] ?? null) === null ? null : strtolower((string) $row['CHARACTER_SET_NAME']);
            $actualCollation = ($row['COLLATION_NAME'] ?? null) === null ? null : strtolower((string) $row['COLLATION_NAME']);
            if ($actualCharset !== $charset || $actualCollation !== $collation) {
                throw new \RuntimeException('Incompatible prequalification schema: charset mismatch.');
            }
            if (strtoupper((string) ($row['IS_NULLABLE'] ?? '')) !== $nullable) {
                throw new \RuntimeException('Incompatible prequalification schema: column definition mismatch.');
            }
            if ($name === 'reasons') {
                if ($actualType === 'longtext' || $actualDataType === 'longtext') {
                    $reasonsIsLongtext = true;
                    continue;
                }
                throw new \RuntimeException('Incompatible prequalification schema: reasons JSON definition mismatch.');
            }
            if ($name === 'evaluated_at') {
                // Display width varies (MariaDB keeps bigint(20) unsigned,
                // MySQL 8 reports bigint unsigned); pin only the type.
                if (preg_match('/\Abigint(\(\d+\))? unsigned\z/D', $actualType) !== 1) {
                    throw new \RuntimeException('Incompatible prequalification schema: column definition mismatch.');
                }
                continue;
            }
            if ($actualType !== $type) {
                throw new \RuntimeException('Incompatible prequalification schema: column definition mismatch.');
            }
        }
        if ($reasonsIsLongtext) {
            $create = $db->get_row("SHOW CREATE TABLE `$table`", ARRAY_A);
            if (!is_array($create) || (string) ($db->last_error ?? '') !== '') {
                throw new \RuntimeException('Prequalification schema metadata read failed.');
            }
            $createSql = (string) ($create['Create Table'] ?? '');
            if (preg_match('/CHECK\s*\(\s*json_valid\s*\(\s*`?reasons`?\s*\)\s*\)/i', $createSql) !== 1) {
                throw new \RuntimeException('Incompatible prequalification schema: reasons JSON definition mismatch.');
            }
        }
    }

    // ------------------------------------------------------------------
    // Config persistence (validation + option write + readback verify).
    // ------------------------------------------------------------------

    /**
     * Validates with the engine and persists to the rules option
     * (autoload=false) with a strict readback check. Returns false and
     * leaves the option untouched when the config is invalid. Callers
     * outside saveRulesAdminPost own nonce/capability enforcement.
     */
    public function saveConfig(array $config): bool
    {
        $valid = CommercialPrequalification::validateConfig($config);
        if ($valid === null || !function_exists('update_option') || !function_exists('get_option')) {
            return false;
        }
        try {
            $json = json_encode($valid, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
            if (!is_string($json)) {
                return false;
            }
            update_option(CommercialPrequalification::OPTION, $json, false);
            return get_option(CommercialPrequalification::OPTION) === $json;
        } catch (\Throwable) {
            return false;
        }
    }

    // ------------------------------------------------------------------
    // Record -> DB row mapping (pure).
    // ------------------------------------------------------------------

    /**
     * category_key: sha256 of lowercased, trimmed categories joined with
     * ',' (null when there are none). provider_key: supplier_store_id
     * when present, else store (null when both empty), capped at 64.
     * primary_reason: first (code-sorted) reason code, or null.
     */
    public static function rowFromRecord(array $record): array
    {
        $codes = [];
        foreach ((array) ($record['reasons'] ?? []) as $reason) {
            if (is_array($reason) && is_string($reason['code'] ?? null) && $reason['code'] !== '') {
                $codes[] = $reason['code'];
            }
        }
        $categories = [];
        foreach ((array) ($record['categories'] ?? []) as $category) {
            if (is_string($category) && trim($category) !== '') {
                $categories[] = trim($category);
            }
        }
        $dataRef = is_array($record['data_ref'] ?? null) ? $record['data_ref'] : [];
        $provider = $record['supplier_store_id'] ?? null;
        if (!is_string($provider) || trim($provider) === '') {
            $store = $record['store'] ?? null;
            $provider = is_string($store) && trim($store) !== '' ? trim($store) : null;
        } else {
            $provider = trim($provider);
        }
        return [
            'identity' => (string) ($record['identity'] ?? ''),
            'observed_at' => (string) ($dataRef['observed_at'] ?? ''),
            'digest' => (string) ($dataRef['payload_sha256'] ?? ''),
            'config_sha256' => (string) ($record['config_sha256'] ?? ''),
            'status' => (string) ($record['status'] ?? ''),
            'reasons' => (string) (json_encode($codes, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) ?: '[]'),
            'primary_reason' => $codes[0] ?? null,
            'category' => $categories === [] ? null : self::truncate(implode(', ', $categories), 512),
            'category_key' => $categories === [] ? null : hash('sha256', implode(',', array_map(
                static fn(string $c): string => self::lower(trim($c)), $categories))),
            'provider_key' => $provider === null ? null : self::truncate($provider, 64),
            'rules_version' => (string) ($record['rules_version'] ?? ''),
            'evaluated_at' => (int) ($record['evaluated_at'] ?? 0),
            'record_payload' => (string) (json_encode($record, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) ?: ''),
        ];
    }

    // ------------------------------------------------------------------
    // Batch evaluation.
    // ------------------------------------------------------------------

    /**
     * Evaluates one keyset page of latest-per-identity catalog rows.
     *
     * @return array{scanned:int,changed:int,skipped:int,anomalies:int,evaluated_at:int,done:bool}
     */
    public function runBatch(int $batchSize = 500, bool $full = false): array
    {
        $batchSize = max(1, min(1000, $batchSize));
        $config = $this->resolveConfig();
        $configSha = CommercialPrequalification::configSha256($config);
        $rulesVersion = $config['rules_version'];
        $asOf = $this->resolveNow();

        $cursor = null;
        if (!$full) {
            $checkpoint = $this->loadCheckpoint();
            if ($checkpoint !== null
                && ($checkpoint['config_sha256'] ?? null) === $configSha
                && ($checkpoint['rules_version'] ?? null) === $rulesVersion
                && ($checkpoint['done'] ?? false) !== true) {
                $cursor = $checkpoint['cursor'] ?? null;
            }
        }

        // One probe row past the page distinguishes "exactly exhausted"
        // from "more rows remain" without an extra empty batch.
        $fetched = $this->callLatestChunk($cursor, $batchSize + 1);
        $rows = array_slice($fetched, 0, $batchSize);
        $scanned = count($rows);
        $done = count($fetched) <= $batchSize;
        $changedRows = [];
        $skipped = 0;
        $anomalies = 0;

        if ($scanned > 0) {
            $identities = [];
            foreach ($rows as $row) {
                if (is_array($row) && is_string($row['identity'] ?? null) && $row['identity'] !== '') {
                    $identities[] = $row['identity'];
                }
            }
            $existing = $this->callLoadExisting($identities);
            $duplicateCounts = $this->callDuplicateCounts($rows);

            foreach ($rows as $row) {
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
                $prior = $existing[$row['identity']] ?? null;
                if (is_array($prior)) {
                    $sameSlot = (string) ($prior['observed_at'] ?? '') === $row['observed_at'];
                    if ($sameSlot && !hash_equals((string) ($prior['digest'] ?? ''), $row['digest'])) {
                        ++$anomalies;
                        continue;
                    }
                    if ($sameSlot
                        && hash_equals((string) ($prior['digest'] ?? ''), $row['digest'])
                        && (string) ($prior['rules_version'] ?? '') === $rulesVersion
                        && hash_equals((string) ($prior['config_sha256'] ?? ''), $configSha)) {
                        ++$skipped;
                        continue;
                    }
                }
                $normalized = CommercialPrequalification::normalize($row);
                $dupCount = $normalized['sku'] === null ? 0 : (int) ($duplicateCounts[$row['identity']] ?? 0);
                if ($dupCount < 0) {
                    $dupCount = 0;
                }
                $record = CommercialPrequalification::evaluate(
                    $normalized, $config, $asOf, ['sku_duplicate_count' => $dupCount]);
                $changedRows[] = self::rowFromRecord($record);
            }
        }

        if ($changedRows !== []) {
            $this->callUpsert($changedRows);
        }

        $lastIdentity = $scanned > 0 && is_array($rows[$scanned - 1]) ? ($rows[$scanned - 1]['identity'] ?? null) : null;
        $this->saveCheckpoint([
            'schema' => self::CHECKPOINT_SCHEMA,
            'cursor' => $done ? null : (is_string($lastIdentity) ? $lastIdentity : $cursor),
            'done' => $done,
            'config_sha256' => $configSha,
            'rules_version' => $rulesVersion,
            'evaluated_at' => $asOf,
            'updated_at' => $asOf,
        ]);

        return [
            'scanned' => $scanned,
            'changed' => count($changedRows),
            'skipped' => $skipped,
            'anomalies' => $anomalies,
            'evaluated_at' => $asOf,
            'done' => $done,
        ];
    }

    /**
     * Loops runBatch reusing the saved checkpoint (full=true resets the
     * cursor on the first batch only). Propagates a mid-run failure after
     * the last successful checkpoint, so a restart resumes in place.
     *
     * @return array{scanned:int,changed:int,skipped:int,anomalies:int,evaluated_at:int,done:bool,batches:int}
     */
    public function runAll(?int $batchSize = null, bool $full = false): array
    {
        $batchSize = max(1, min(1000, $batchSize ?? 500));
        $totals = ['scanned' => 0, 'changed' => 0, 'skipped' => 0, 'anomalies' => 0, 'evaluated_at' => 0, 'done' => false, 'batches' => 0];
        $first = true;
        while (true) {
            if ($totals['batches'] >= 10000) {
                throw new \RuntimeException('Prequalification batch loop did not terminate.');
            }
            $batch = $this->runBatch($batchSize, $full && $first);
            $first = false;
            ++$totals['batches'];
            $totals['scanned'] += $batch['scanned'];
            $totals['changed'] += $batch['changed'];
            $totals['skipped'] += $batch['skipped'];
            $totals['anomalies'] += $batch['anomalies'];
            $totals['evaluated_at'] = $batch['evaluated_at'];
            if ($batch['done']) {
                $totals['done'] = true;
                return $totals;
            }
        }
    }

    // ------------------------------------------------------------------
    // Simulation: read-only, writes no rows and no checkpoint.
    // ------------------------------------------------------------------

    /**
     * @return array Valid candidate: engine simulate shape plus
     *               'valid' => true. Invalid candidate: 'valid' => false
     *               with zeroed counts and null identity fields.
     */
    public function simulateCandidate(array $candidateConfig, int $asOf): array
    {
        $validated = CommercialPrequalification::validateConfig($candidateConfig);
        if ($validated === null) {
            return [
                'valid' => false,
                'config_sha256' => null,
                'rules_version' => null,
                'counts_by_status' => ['apto' => 0, 'en_observacion' => 0, 'descartado_temporal' => 0],
                'counts_by_reason' => array_fill_keys(CommercialPrequalification::RULE_CODES, 0),
                'apto_identities' => [],
            ];
        }

        $countsByStatus = ['apto' => 0, 'en_observacion' => 0, 'descartado_temporal' => 0];
        $countsByReason = array_fill_keys(CommercialPrequalification::RULE_CODES, 0);
        $aptoIdentities = [];
        $cursor = null;
        $batches = 0;
        while (true) {
            if (++$batches > 10000) {
                throw new \RuntimeException('Prequalification simulation did not terminate.');
            }
            $rows = $this->callLatestChunk($cursor, 500);
            if ($rows === []) {
                break;
            }
            $usable = [];
            $normalizedRows = [];
            foreach ($rows as $row) {
                if (!is_array($row) || !is_string($row['identity'] ?? null) || $row['identity'] === ''
                    || !is_string($row['observed_at'] ?? null) || !is_string($row['digest'] ?? null)
                    || (!is_string($row['payload'] ?? null) && !is_array($row['payload'] ?? null))) {
                    continue;
                }
                $payload = $row['payload'];
                if (is_array($payload)) {
                    $encoded = json_encode($payload, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
                    $payload = is_string($encoded) ? $encoded : '';
                }
                if (!hash_equals($row['digest'], hash('sha256', $payload))) {
                    continue;
                }
                $usable[] = $row;
                $normalizedRows[] = CommercialPrequalification::normalize($row);
            }
            if ($normalizedRows !== []) {
                $duplicateCounts = $this->callDuplicateCounts($usable);
                $contextFor = static function (array $normalized) use ($duplicateCounts): array {
                    $count = ($normalized['sku'] ?? null) === null ? 0 : (int) ($duplicateCounts[$normalized['identity'] ?? ''] ?? 0);
                    return ['sku_duplicate_count' => max(0, $count)];
                };
                $chunk = CommercialPrequalification::simulate($normalizedRows, $validated, $asOf, $contextFor);
                foreach ($countsByStatus as $status => $_) {
                    $countsByStatus[$status] += (int) ($chunk['counts_by_status'][$status] ?? 0);
                }
                foreach ($countsByReason as $code => $_) {
                    $countsByReason[$code] += (int) ($chunk['counts_by_reason'][$code] ?? 0);
                }
                $aptoIdentities = array_merge($aptoIdentities, $chunk['apto_identities']);
            }
            $last = $rows[count($rows) - 1];
            $cursor = is_array($last) && is_string($last['identity'] ?? null) ? $last['identity'] : $cursor;
            if (count($rows) < 500) {
                break;
            }
        }

        return [
            'valid' => true,
            'config_sha256' => CommercialPrequalification::configSha256($validated),
            'rules_version' => $validated['rules_version'],
            'counts_by_status' => $countsByStatus,
            'counts_by_reason' => $countsByReason,
            'apto_identities' => $aptoIdentities,
        ];
    }

    // ------------------------------------------------------------------
    // Aggregates / reads. All filter rules_version to the explicit
    // parameter or, when null, the currently resolved config version.
    // With the resultRows seam these compute in PHP over the fake rows;
    // otherwise they run indexed $wpdb queries over the result table.
    // ------------------------------------------------------------------

    /** @return array{apto:int,en_observacion:int,descartado_temporal:int} */
    public function countsByStatus(?string $rulesVersion = null): array
    {
        $version = $this->resolveRulesVersion($rulesVersion);
        $counts = ['apto' => 0, 'en_observacion' => 0, 'descartado_temporal' => 0];
        if ($this->resultRowsSeam !== null) {
            foreach ($this->seamResultRows() as $row) {
                if ((string) ($row['rules_version'] ?? '') === $version
                    && isset($counts[(string) ($row['status'] ?? '')])) {
                    ++$counts[(string) $row['status']];
                }
            }
            return $counts;
        }
        if (!$this->prodResultTableExists()) {
            return $counts;
        }
        $db = $this->requireWpdb();
        $table = $this->resultTable();
        $rows = $db->get_results($db->prepare(
            "SELECT status, COUNT(*) AS n FROM `$table` WHERE rules_version = %s GROUP BY status", $version), ARRAY_A);
        if (!is_array($rows) || $db->last_error !== '') {
            throw new \RuntimeException('Prequalification aggregate read failed.');
        }
        foreach ($rows as $row) {
            $status = (string) ($row['status'] ?? '');
            if (isset($counts[$status])) {
                $counts[$status] = (int) ($row['n'] ?? 0);
            }
        }
        return $counts;
    }

    /**
     * @return array<string,int> primary_reason => count; results with no
     *         reason (apto) group under the empty-string key.
     */
    public function countsByPrimaryReason(?string $status = null, ?string $rulesVersion = null): array
    {
        if ($status !== null) {
            $this->assertStatus($status);
        }
        $version = $this->resolveRulesVersion($rulesVersion);
        if ($this->resultRowsSeam !== null) {
            $counts = [];
            foreach ($this->seamResultRows() as $row) {
                if ((string) ($row['rules_version'] ?? '') !== $version) {
                    continue;
                }
                if ($status !== null && (string) ($row['status'] ?? '') !== $status) {
                    continue;
                }
                $key = (string) ($row['primary_reason'] ?? '');
                $counts[$key] = ($counts[$key] ?? 0) + 1;
            }
            uksort($counts, static function (string $a, string $b) use ($counts): int {
                return $counts[$b] <=> $counts[$a] ?: strcmp($a, $b);
            });
            return $counts;
        }
        if (!$this->prodResultTableExists()) {
            return [];
        }
        $db = $this->requireWpdb();
        $table = $this->resultTable();
        $sql = "SELECT primary_reason, COUNT(*) AS n FROM `$table` WHERE rules_version = %s";
        $args = [$version];
        if ($status !== null) {
            $sql .= ' AND status = %s';
            $args[] = $status;
        }
        $sql .= ' GROUP BY primary_reason ORDER BY n DESC, primary_reason ASC';
        $rows = $db->get_results($db->prepare($sql, ...$args), ARRAY_A);
        if (!is_array($rows) || $db->last_error !== '') {
            throw new \RuntimeException('Prequalification aggregate read failed.');
        }
        $counts = [];
        foreach ($rows as $row) {
            $counts[(string) ($row['primary_reason'] ?? '')] = (int) ($row['n'] ?? 0);
        }
        return $counts;
    }

    /** @return list<array{category_key:?string,category:?string,count:int}> */
    public function countsByCategory(?string $status = null, ?string $rulesVersion = null): array
    {
        if ($status !== null) {
            $this->assertStatus($status);
        }
        $version = $this->resolveRulesVersion($rulesVersion);
        if ($this->resultRowsSeam !== null) {
            $groups = [];
            foreach ($this->seamResultRows() as $row) {
                if ((string) ($row['rules_version'] ?? '') !== $version) {
                    continue;
                }
                if ($status !== null && (string) ($row['status'] ?? '') !== $status) {
                    continue;
                }
                $key = (string) ($row['category_key'] ?? '');
                if (!isset($groups[$key])) {
                    $groups[$key] = [
                        'category_key' => ($row['category_key'] ?? null) === null ? null : (string) $row['category_key'],
                        'category' => ($row['category'] ?? null) === null ? null : (string) $row['category'],
                        'count' => 0,
                    ];
                }
                ++$groups[$key]['count'];
            }
            $out = array_values($groups);
            usort($out, static fn(array $a, array $b): int => $b['count'] <=> $a['count']
                ?: strcmp((string) ($a['category'] ?? ''), (string) ($b['category'] ?? '')));
            return $out;
        }
        if (!$this->prodResultTableExists()) {
            return [];
        }
        $db = $this->requireWpdb();
        $table = $this->resultTable();
        $sql = "SELECT category_key, MAX(category) AS category, COUNT(*) AS n FROM `$table` WHERE rules_version = %s";
        $args = [$version];
        if ($status !== null) {
            $sql .= ' AND status = %s';
            $args[] = $status;
        }
        $sql .= ' GROUP BY category_key ORDER BY n DESC, category ASC';
        $rows = $db->get_results($db->prepare($sql, ...$args), ARRAY_A);
        if (!is_array($rows) || $db->last_error !== '') {
            throw new \RuntimeException('Prequalification aggregate read failed.');
        }
        $out = [];
        foreach ($rows as $row) {
            $out[] = [
                'category_key' => ($row['category_key'] ?? null) === null ? null : (string) $row['category_key'],
                'category' => ($row['category'] ?? null) === null ? null : (string) $row['category'],
                'count' => (int) ($row['n'] ?? 0),
            ];
        }
        return $out;
    }

    /**
     * Keyset page over one status, ORDER BY identity ASC.
     *
     * @return list<array> Result-table rows (table column shape;
     *                     reasons/record_payload remain JSON strings).
     */
    public function listByStatus(
        string $status,
        ?string $categoryKey = null,
        ?string $providerKey = null,
        ?string $cursorIdentity = null,
        int $limit = 50,
        ?string $rulesVersion = null,
    ): array {
        $this->assertStatus($status);
        $version = $this->resolveRulesVersion($rulesVersion);
        $limit = max(1, min(500, $limit));
        if ($this->resultRowsSeam !== null) {
            $out = [];
            foreach ($this->seamResultRows() as $row) {
                if ((string) ($row['rules_version'] ?? '') !== $version
                    || (string) ($row['status'] ?? '') !== $status) {
                    continue;
                }
                if ($categoryKey !== null && (string) ($row['category_key'] ?? '') !== $categoryKey) {
                    continue;
                }
                if ($providerKey !== null && (string) ($row['provider_key'] ?? '') !== $providerKey) {
                    continue;
                }
                if ($cursorIdentity !== null && strcmp((string) ($row['identity'] ?? ''), $cursorIdentity) <= 0) {
                    continue;
                }
                $out[] = self::normalizeResultRow($row);
            }
            usort($out, static fn(array $a, array $b): int => strcmp((string) $a['identity'], (string) $b['identity']));
            return array_slice($out, 0, $limit);
        }
        if (!$this->prodResultTableExists()) {
            return [];
        }
        $db = $this->requireWpdb();
        $table = $this->resultTable();
        $sql = 'SELECT ' . implode(',', self::COLUMNS) . " FROM `$table` WHERE status = %s AND rules_version = %s";
        $args = [$status, $version];
        if ($categoryKey !== null) {
            $sql .= ' AND category_key = %s';
            $args[] = $categoryKey;
        }
        if ($providerKey !== null) {
            $sql .= ' AND provider_key = %s';
            $args[] = $providerKey;
        }
        if ($cursorIdentity !== null) {
            $sql .= ' AND identity > %s';
            $args[] = $cursorIdentity;
        }
        $sql .= ' ORDER BY identity ASC LIMIT %d';
        $args[] = $limit;
        $rows = $db->get_results($db->prepare($sql, ...$args), ARRAY_A);
        if (!is_array($rows) || $db->last_error !== '') {
            throw new \RuntimeException('Prequalification list read failed.');
        }
        return array_map(static fn(array $row): array => self::normalizeResultRow($row), $rows);
    }

    /** One current-rules result row by identity, or null. */
    public function getResult(string $identity, ?string $rulesVersion = null): ?array
    {
        if (preg_match('/\A[a-f0-9]{64}\z/D', $identity) !== 1) {
            throw new \InvalidArgumentException('Invalid prequalification identity.');
        }
        $version = $this->resolveRulesVersion($rulesVersion);
        if ($this->resultRowsSeam !== null) {
            foreach ($this->seamResultRows() as $row) {
                if ((string) ($row['identity'] ?? '') === $identity
                    && (string) ($row['rules_version'] ?? '') === $version) {
                    return self::normalizeResultRow($row);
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
            'SELECT ' . implode(',', self::COLUMNS) . " FROM `$table` WHERE identity = %s AND rules_version = %s",
            $identity, $version), ARRAY_A);
        if ($db->last_error !== '') {
            throw new \RuntimeException('Prequalification result read failed.');
        }
        return is_array($row) ? self::normalizeResultRow($row) : null;
    }

    // ------------------------------------------------------------------
    // Seam dispatch + production $wpdb implementations.
    // ------------------------------------------------------------------

    private function resolveConfig(): array
    {
        $candidate = null;
        if ($this->hasConfigSeam) {
            $candidate = is_callable($this->configSeam) ? ($this->configSeam)() : $this->configSeam;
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

    private function resolveRulesVersion(?string $rulesVersion): string
    {
        if ($rulesVersion !== null) {
            if (preg_match('/\Aprequal-\d+\.\d+\.\d+\z/D', $rulesVersion) !== 1) {
                throw new \InvalidArgumentException('Invalid prequalification rules version.');
            }
            return $rulesVersion;
        }
        return $this->resolveConfig()['rules_version'];
    }

    private function assertStatus(string $status): void
    {
        if (!in_array($status, self::STATUSES, true)) {
            throw new \InvalidArgumentException('Invalid prequalification status.');
        }
    }

    private function requireWpdb(): object
    {
        if (!is_object($this->wpdb) || !isset($this->wpdb->prefix)) {
            throw new \RuntimeException('Prequalification store requires a wpdb handle or injected seams.');
        }
        return $this->wpdb;
    }

    private function resultTable(): string
    {
        $db = $this->requireWpdb();
        $table = (string) $db->prefix . self::TABLE_SUFFIX;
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
            throw new \RuntimeException('Prequalification table check failed.');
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

    private function prodLatestChunk(?string $cursor, int $limit): array
    {
        $table = $this->catalogTable();
        if (!$this->prodTableExists($table)) {
            return [];
        }
        $db = $this->requireWpdb();
        $sql = "WITH latest AS (
                SELECT t.identity,t.observed_at,t.digest,t.payload FROM `$table` t
                JOIN (SELECT identity,MAX(observed_at) latest_at FROM `$table` GROUP BY identity) l
                ON l.identity=t.identity AND l.latest_at=t.observed_at
            ) SELECT identity,observed_at,digest,payload FROM latest WHERE identity > %s ORDER BY identity ASC LIMIT %d";
        $rows = $db->get_results($db->prepare($sql, $cursor ?? '', $limit), ARRAY_A);
        if (!is_array($rows) || $db->last_error !== '') {
            throw new \RuntimeException('Prequalification catalog read failed.');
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
        $rows = $db->get_results($db->prepare(
            "SELECT identity,observed_at,digest,config_sha256,rules_version,evaluated_at FROM `$table` WHERE identity IN ($placeholders)",
            ...$identities), ARRAY_A);
        if (!is_array($rows) || $db->last_error !== '') {
            throw new \RuntimeException('Prequalification existing-result read failed.');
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
     * Production upsert, chunked at 100 rows per INSERT statement to bound
     * statement size (packet/placeholder limits) for full batches. Uses
     * the `` `col`=VALUES(`col`) `` update syntax: MariaDB rejects the
     * INSERT ... AS row-alias form, which is MySQL-only syntax,
     * and wpdb exposes no supported way to toggle its current-query
     * charset check around the INSERT. The identity primary key is
     * excluded from the update list. On failure the thrown
     * RuntimeException surfaces that chunk's sanitized $db->last_error
     * (control characters stripped, capped at 300 characters, 'unknown'
     * when empty) so operators can discriminate write failures. DB error
     * text may include offending value bytes (hashes/catalog text, no
     * customer data) and is only surfaced to authenticated operators
     * (the ajax path returns an empty 503).
     */
    private function prodUpsert(array $rows): void
    {
        $db = $this->requireWpdb();
        $table = $this->resultTable();
        $columns = self::COLUMNS;
        $updates = implode(',', array_map(
            static fn(string $c): string => "`$c`=VALUES(`$c`)", array_slice($columns, 1)));
        foreach (array_chunk($rows, 100) as $chunkRows) {
            $valueRows = [];
            $args = [];
            foreach ($chunkRows as $row) {
                $cells = [];
                foreach ($columns as $column) {
                    $value = $row[$column] ?? null;
                    if ($value === null) {
                        $cells[] = 'NULL';
                    } elseif ($column === 'evaluated_at') {
                        $cells[] = '%d';
                        $args[] = (int) $value;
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
                $detail = self::truncate(
                    (string) preg_replace('/[\x00-\x1F\x7F]/', '', (string) ($db->last_error ?? '')), 300);
                throw new \RuntimeException(
                    'Prequalification result write failed: ' . ($detail === '' ? 'unknown' : $detail));
            }
        }
    }

    /** @return array<string,int> identity => duplicate (store,sku) count */
    private function callDuplicateCounts(array $chunkRows): array
    {
        if ($this->duplicateCountsSeam !== null) {
            $map = ($this->duplicateCountsSeam)($chunkRows);
            if (!is_array($map)) {
                throw new \RuntimeException('Duplicate-counts seam must return an array map.');
            }
            return $map;
        }
        return $this->prodDuplicateCounts($chunkRows);
    }

    /**
     * One GROUP BY query per batch, restricted to the chunk's distinct
     * (store, sku) pairs over the latest-per-identity catalog set.
     */
    private function prodDuplicateCounts(array $chunkRows): array
    {
        $counts = [];
        $pairs = [];
        foreach ($chunkRows as $row) {
            if (!is_array($row) || !is_string($row['identity'] ?? null) || $row['identity'] === '') {
                continue;
            }
            $counts[$row['identity']] = 0;
            $normalized = CommercialPrequalification::normalize($row);
            if ($normalized['sku'] === null) {
                continue;
            }
            $pairs[$normalized['store'] . "\0" . $normalized['sku']] = [$normalized['store'], $normalized['sku']];
        }
        if ($pairs === []) {
            return $counts;
        }
        $table = $this->catalogTable();
        if (!$this->prodTableExists($table)) {
            return $counts;
        }
        $conditions = [];
        $args = [];
        foreach ($pairs as [$store, $sku]) {
            $conditions[] = "(TRIM(JSON_VALUE(payload,'\$.store')) = %s AND TRIM(JSON_VALUE(payload,'\$.sku')) = %s)";
            $args[] = $store;
            $args[] = $sku;
        }
        $db = $this->requireWpdb();
        $sql = "WITH latest AS (
                SELECT t.identity,t.payload FROM `$table` t
                JOIN (SELECT identity,MAX(observed_at) latest_at FROM `$table` GROUP BY identity) l
                ON l.identity=t.identity AND l.latest_at=t.observed_at
            ) SELECT TRIM(JSON_VALUE(payload,'\$.store')) AS store_key,
                     TRIM(JSON_VALUE(payload,'\$.sku')) AS sku_key, COUNT(*) AS n
              FROM latest WHERE " . implode(' OR ', $conditions) . ' GROUP BY store_key, sku_key';
        $rows = $db->get_results($db->prepare($sql, ...$args), ARRAY_A);
        if (!is_array($rows) || $db->last_error !== '') {
            throw new \RuntimeException('Prequalification duplicate-count read failed.');
        }
        $byPair = [];
        foreach ($rows as $row) {
            $byPair[(string) ($row['store_key'] ?? '') . "\0" . (string) ($row['sku_key'] ?? '')] = (int) ($row['n'] ?? 0);
        }
        foreach ($chunkRows as $row) {
            if (!is_array($row) || !is_string($row['identity'] ?? null)) {
                continue;
            }
            $normalized = CommercialPrequalification::normalize($row);
            if ($normalized['sku'] === null) {
                $counts[$row['identity']] = 0;
                continue;
            }
            $counts[$row['identity']] = $byPair[$normalized['store'] . "\0" . $normalized['sku']] ?? 0;
        }
        return $counts;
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

    private function loadCheckpoint(): ?array
    {
        if ($this->checkpointLoadSeam !== null) {
            $checkpoint = ($this->checkpointLoadSeam)();
            return self::validateCheckpoint($checkpoint);
        }
        return self::validateCheckpoint($this->prodLoadCheckpoint());
    }

    private function prodLoadCheckpoint(): mixed
    {
        if (!function_exists('get_option')) {
            return null;
        }
        try {
            $raw = get_option(self::CHECKPOINT_OPTION, false);
        } catch (\Throwable) {
            return null;
        }
        if (is_array($raw)) {
            return $raw;
        }
        if (!is_string($raw) || $raw === '') {
            return null;
        }
        $decoded = json_decode($raw, true, 12);
        return is_array($decoded) ? $decoded : null;
    }

    private function saveCheckpoint(array $checkpoint): void
    {
        if ($this->checkpointSaveSeam !== null) {
            if (($this->checkpointSaveSeam)($checkpoint) === false) {
                throw new \RuntimeException('Prequalification checkpoint save failed.');
            }
            return;
        }
        if (!$this->prodSaveCheckpoint($checkpoint)) {
            throw new \RuntimeException('Prequalification checkpoint save failed.');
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

    private static function validateCheckpoint(mixed $checkpoint): ?array
    {
        if (!is_array($checkpoint)
            || ($checkpoint['schema'] ?? null) !== self::CHECKPOINT_SCHEMA
            || !(($checkpoint['cursor'] ?? null) === null
                || (is_string($checkpoint['cursor'] ?? null) && preg_match('/\A[a-f0-9]{64}\z/D', $checkpoint['cursor']) === 1))
            || !is_bool($checkpoint['done'] ?? null)
            || !is_string($checkpoint['config_sha256'] ?? null)
            || preg_match('/\A[a-f0-9]{64}\z/D', $checkpoint['config_sha256']) !== 1
            || !is_string($checkpoint['rules_version'] ?? null)
            || preg_match('/\Aprequal-\d+\.\d+\.\d+\z/D', $checkpoint['rules_version']) !== 1
            || !is_int($checkpoint['evaluated_at'] ?? null) || $checkpoint['evaluated_at'] < 0
            || !is_int($checkpoint['updated_at'] ?? null) || $checkpoint['updated_at'] < 0) {
            return null;
        }
        return [
            'schema' => self::CHECKPOINT_SCHEMA,
            'cursor' => $checkpoint['cursor'],
            'done' => $checkpoint['done'],
            'config_sha256' => $checkpoint['config_sha256'],
            'rules_version' => $checkpoint['rules_version'],
            'evaluated_at' => $checkpoint['evaluated_at'],
            'updated_at' => $checkpoint['updated_at'],
        ];
    }

    private static function normalizeResultRow(array $row): array
    {
        $out = [];
        foreach (self::COLUMNS as $column) {
            $value = $row[$column] ?? null;
            if ($column === 'evaluated_at') {
                $out[$column] = (int) ($value ?? 0);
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
