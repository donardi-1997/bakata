<?php
declare(strict_types=1);

namespace Bakata\AgentDashboard;

final class Dashboard
{
    public const REPORT_OPTION = 'bakata_bba_latest_report_v1';
    public const REVIEW_OPTION = 'bakata_bba_latest_review_v1';
    private const MAX_BYTES = 131072;
    private const AGENT_ORDER = [
        'product_hunter',
        'market',
        'supplier',
        'financial_controller',
        'pricing',
        'growth',
        'creative',
        'ads',
        'inventory',
        'operations',
        'customer_experience',
        'director',
    ];
    private const MODEL_IDS = [
        'openai.gpt-oss-120b-1:0',
        'openai.gpt-oss-20b-1:0',
        'us.amazon.nova-2-lite-v1:0',
    ];
    private const MAX_TOOL_CALLS_PER_AGENT = 3;
    private const MAX_TOOL_CALLS_PER_RUN = 36;
    private const REPORT_KEYS = [
        'schema',
        'run_id',
        'input_digest',
        'mode',
        'status',
        'agent_order',
        'decision_summary',
        'completed_agent_count',
        'blocked_agents',
        'reports',
        'telemetry',
        'usage',
        'human_approval_required',
        'execution_enabled',
        'commercial_authorized',
        'actions_taken',
    ];
    private const OPTIONAL_REPORT_KEYS = [
        'persistence_status',
        's3_export_status',
        's3_result_ref',
        's3_result_version_id',
        'source_snapshot',
    ];

    public function register(): void
    {
        add_action('admin_menu', [$this, 'addMenu']);
        add_action('admin_post_bakata_bba_import', [$this, 'importPost']);
        add_action('admin_post_bakata_bba_review', [$this, 'reviewPost']);
    }

    public static function validateReport(string $raw): ?array
    {
        if ($raw === '' || strlen($raw) > self::MAX_BYTES || !function_exists('json_decode')) {
            return null;
        }
        try {
            $report = json_decode($raw, true, 24, JSON_THROW_ON_ERROR);
        } catch (\JsonException) {
            return null;
        }
        if (!is_array($report)) {
            return null;
        }
        $actual = array_keys($report);
        if (
            array_diff(self::REPORT_KEYS, $actual) !== []
            || array_diff($actual, [...self::REPORT_KEYS, ...self::OPTIONAL_REPORT_KEYS]) !== []
        ) {
            return null;
        }
        if (
            ($report['schema'] ?? null) !== 'bakata-bba-run-result-v1'
            || !is_string($report['run_id'] ?? null)
            || !preg_match('/\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\z/D', $report['run_id'])
            || !is_string($report['input_digest'] ?? null)
            || !preg_match('/\A[0-9a-f]{64}\z/D', $report['input_digest'])
            || ($report['mode'] ?? null) !== 'synthetic'
            || !in_array($report['status'] ?? null, ['completed', 'partial', 'blocked'], true)
            || ($report['agent_order'] ?? null) !== self::AGENT_ORDER
            || !is_int($report['completed_agent_count'] ?? null)
            || $report['completed_agent_count'] < 0
            || $report['completed_agent_count'] > 12
            || !is_array($report['blocked_agents'] ?? null)
            || !array_is_list($report['blocked_agents'])
            || !is_array($report['reports'] ?? null)
            || !array_is_list($report['reports'])
            || count($report['reports']) !== 12
            || !is_array($report['telemetry'] ?? null)
            || !array_is_list($report['telemetry'])
            || count($report['telemetry']) > 12
            || ($report['human_approval_required'] ?? null) !== true
            || ($report['execution_enabled'] ?? null) !== false
            || ($report['commercial_authorized'] ?? null) !== false
            || ($report['actions_taken'] ?? null) !== []
        ) {
            return null;
        }

        $completed = 0;
        $blocked = [];
        $agentEvidenceRefs = [];
        foreach (self::AGENT_ORDER as $index => $agentId) {
            $row = $report['reports'][$index] ?? null;
            $rowKeys = is_array($row) ? array_keys($row) : [];
            $expectedRowKeys = [
                'run_id',
                'agent_id',
                'status',
                'summary',
                'evidence_refs',
                'unknowns',
                'recommendation',
                'human_approval_required',
                'actions_taken',
                'runtime_status',
            ];
            if (
                !is_array($row)
                || array_diff($expectedRowKeys, $rowKeys) !== []
                || array_diff($rowKeys, $expectedRowKeys) !== []
                || ($row['run_id'] ?? null) !== $report['run_id']
                || ($row['agent_id'] ?? null) !== $agentId
                || !in_array($row['status'] ?? null, ['recommendation', 'blocked'], true)
                || !in_array($row['runtime_status'] ?? null, ['completed', 'blocked'], true)
                || ($row['human_approval_required'] ?? null) !== true
                || ($row['actions_taken'] ?? null) !== []
                || !is_string($row['summary'] ?? null)
                || strlen($row['summary']) > 800
                || !is_string($row['recommendation'] ?? null)
                || strlen($row['recommendation']) > 1200
                || !is_array($row['evidence_refs'] ?? null)
                || !array_is_list($row['evidence_refs'])
                || !is_array($row['unknowns'] ?? null)
                || !array_is_list($row['unknowns'])
                || count($row['evidence_refs']) > 20
                || count($row['unknowns']) > 20
            ) {
                return null;
            }
            if ($row['runtime_status'] === 'completed') {
                $completed++;
            } else {
                if ($row['status'] !== 'blocked') {
                    return null;
                }
                $blocked[] = $agentId;
            }
            foreach ($row['evidence_refs'] as $reference) {
                if (!is_string($reference) || !preg_match('/\Asha256:[0-9a-f]{64}\z/D', $reference)) {
                    return null;
                }
                $agentEvidenceRefs[] = $reference;
            }
            foreach ($row['unknowns'] as $unknown) {
                if (!is_string($unknown) || strlen($unknown) > 160) {
                    return null;
                }
            }
        }
        if (
            $completed !== $report['completed_agent_count']
            || $blocked !== $report['blocked_agents']
            || ($report['status'] === 'completed' && $completed !== 12)
            || ($report['status'] === 'partial' && ($completed < 1 || $completed > 11))
            || ($report['status'] === 'blocked' && $completed !== 0)
        ) {
            return null;
        }
        if (!self::validDecisionSummary($report['decision_summary'] ?? null, $report['input_digest'])) {
            return null;
        }
        $knownEvidenceRefs = [];
        foreach ($report['decision_summary']['candidates'] as $candidate) {
            foreach ($candidate['evidence_refs'] as $reference) {
                $knownEvidenceRefs[$reference] = true;
            }
        }
        foreach ($agentEvidenceRefs as $reference) {
            if (!isset($knownEvidenceRefs[$reference])) {
                return null;
            }
        }

        $usage = $report['usage'] ?? null;
        $usageKeys = [
            'agent_count',
            'request_count',
            'tool_call_count',
            'input_tokens',
            'output_tokens',
            'total_tokens',
            'max_request_count',
            'max_output_tokens_per_request',
            'model_ids',
            'cost_usd',
            'cost_note',
        ];
        if (
            !is_array($usage)
            || array_diff($usageKeys, array_keys($usage)) !== []
            || array_diff(array_keys($usage), $usageKeys) !== []
            || !self::boundedInteger($usage['agent_count'] ?? null, 0, 12)
            || $usage['agent_count'] !== $completed
            || !self::boundedInteger($usage['request_count'] ?? null, 0, 36)
            || !self::boundedInteger(
                $usage['tool_call_count'] ?? null,
                0,
                self::MAX_TOOL_CALLS_PER_RUN
            )
            || !self::boundedInteger($usage['input_tokens'] ?? null, 0, 800000)
            || !self::boundedInteger($usage['output_tokens'] ?? null, 0, 18432)
            || !self::boundedInteger($usage['total_tokens'] ?? null, 0, 818432)
            || $usage['total_tokens'] !== $usage['input_tokens'] + $usage['output_tokens']
            || ($usage['max_request_count'] ?? null) !== 36
            || ($usage['max_output_tokens_per_request'] ?? null) !== 512
            || !is_array($usage['model_ids'] ?? null)
            || !array_is_list($usage['model_ids'])
            || count($usage['model_ids']) > 3
            || count(array_unique($usage['model_ids'])) !== count($usage['model_ids'])
            || !is_string($usage['cost_note'] ?? null)
            || strlen($usage['cost_note']) > 240
            || ($usage['cost_usd'] ?? null) !== null
        ) {
            return null;
        }
        foreach ($usage['model_ids'] as $modelId) {
            if (!in_array($modelId, self::MODEL_IDS, true)) {
                return null;
            }
        }
        $telemetryAgents = [];
        foreach ($report['telemetry'] as $event) {
            $eventKeys = is_array($event) ? array_keys($event) : [];
            $allowedEventKeys = [
                'agent_id', 'model_id', 'status', 'request_count', 'tool_call_count',
                'input_tokens', 'output_tokens', 'total_tokens', 'elapsed_ms',
                'request_ids', 'cost_usd', 'cost_note', 'usage_uncertain',
                'error_code', 'checkpoint_status',
            ];
            if (
                !is_array($event)
                || array_diff(['agent_id', 'model_id', 'status', 'request_count',
                    'tool_call_count', 'input_tokens', 'output_tokens', 'total_tokens',
                    'request_ids', 'cost_usd'], $eventKeys) !== []
                || array_diff($eventKeys, $allowedEventKeys) !== []
                || !is_string($event['agent_id'] ?? null)
                || !in_array($event['agent_id'], self::AGENT_ORDER, true)
                || isset($telemetryAgents[$event['agent_id']])
                || !in_array($event['model_id'] ?? null, self::MODEL_IDS, true)
                || !in_array($event['status'] ?? null, ['completed', 'blocked'], true)
                || !self::boundedInteger($event['request_count'] ?? null, 0, 3)
                || !self::boundedInteger(
                    $event['tool_call_count'] ?? null,
                    0,
                    self::MAX_TOOL_CALLS_PER_AGENT
                )
                || !self::boundedInteger($event['input_tokens'] ?? null, 0, 800000)
                || !self::boundedInteger($event['output_tokens'] ?? null, 0, 1536)
                || !self::boundedInteger($event['total_tokens'] ?? null, 0, 801536)
                || $event['total_tokens'] !== $event['input_tokens'] + $event['output_tokens']
                || !is_array($event['request_ids'] ?? null)
                || !array_is_list($event['request_ids'])
                || count($event['request_ids']) > 3
                || ($event['cost_usd'] ?? null) !== null
            ) {
                return null;
            }
            $telemetryAgents[$event['agent_id']] = true;
            foreach ($event['request_ids'] as $requestId) {
                if (!is_string($requestId) || !preg_match('/\A[A-Za-z0-9-]{1,128}\z/D', $requestId)) {
                    return null;
                }
            }
            if (isset($event['error_code'])
                && (!is_string($event['error_code'])
                    || !preg_match('/\A[A-Za-z0-9._-]{1,80}\z/D', $event['error_code']))) {
                return null;
            }
            if (isset($event['checkpoint_status'])
                && !in_array($event['checkpoint_status'], ['failed'], true)) {
                return null;
            }
        }
        if (
            isset($report['s3_result_ref'])
            && (!is_string($report['s3_result_ref'])
                || !preg_match('/\Aruns\/qa\/[A-Za-z0-9._:-]{1,128}\/result\.json\z/D', $report['s3_result_ref']))
        ) {
            return null;
        }
        if (isset($report['persistence_status'])
            && !in_array($report['persistence_status'], ['saved', 'failed', 'not-configured'], true)) {
            return null;
        }
        if (isset($report['s3_export_status'])
            && !in_array($report['s3_export_status'], ['saved', 'failed'], true)) {
            return null;
        }
        if (isset($report['s3_result_version_id'])
            && (!is_string($report['s3_result_version_id'])
                || strlen($report['s3_result_version_id']) > 1024
                || preg_match('/[\x00-\x1f\x7f]/', $report['s3_result_version_id']))) {
            return null;
        }
        if (isset($report['source_snapshot'])) {
            $snapshot = $report['source_snapshot'];
            if (!is_array($snapshot) || !is_string($snapshot['kind'] ?? null)
                || !in_array($snapshot['kind'], ['inline', 's3-versioned'], true)
                || !is_string($snapshot['sha256'] ?? null)
                || !preg_match('/\A[0-9a-f]{64}\z/D', $snapshot['sha256'])) {
                return null;
            }
            if ($snapshot['kind'] === 's3-versioned'
                && (!is_string($snapshot['key'] ?? null)
                    || !preg_match('/\Ainputs\/qa\/[A-Za-z0-9._\/-]{1,180}\.json\z/D', $snapshot['key'])
                    || !is_string($snapshot['version_id'] ?? null)
                    || $snapshot['version_id'] === ''
                    || strlen($snapshot['version_id']) > 1024
                    || preg_match('/[\x00-\x1f\x7f]/', $snapshot['version_id']))) {
                return null;
            }
        }
        return $report;
    }

    private static function validDecisionSummary(mixed $summary, string $inputDigest): bool
    {
        $summaryKeys = [
            'schema', 'mode', 'input_digest', 'coverage_verified',
            'commercial_authorized', 'provider_queries', 'candidates', 'portfolio',
        ];
        if (
            !is_array($summary)
            || array_diff($summaryKeys, array_keys($summary)) !== []
            || array_diff(array_keys($summary), $summaryKeys) !== []
            || ($summary['schema'] ?? null) !== 'bakata-bba-deterministic-decision-v1'
            || ($summary['mode'] ?? null) !== 'synthetic'
            || ($summary['input_digest'] ?? null) !== $inputDigest
            || ($summary['coverage_verified'] ?? null) !== false
            || ($summary['commercial_authorized'] ?? null) !== false
            || ($summary['provider_queries'] ?? null) !== 0
            || !is_array($summary['candidates'] ?? null)
            || !array_is_list($summary['candidates'])
            || count($summary['candidates']) > 20
        ) {
            return false;
        }
        $candidateIds = [];
        foreach ($summary['candidates'] as $candidate) {
            if (
                !is_array($candidate)
                || array_diff(['candidate_id', 'title', 'evidence_refs', 'quality_flags',
                    'stock_reported', 'economics'], array_keys($candidate)) !== []
                || array_diff(array_keys($candidate), ['candidate_id', 'title',
                    'evidence_refs', 'quality_flags', 'stock_reported', 'economics']) !== []
                || !is_string($candidate['candidate_id'] ?? null)
                || !preg_match('/\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\z/D', $candidate['candidate_id'])
                || isset($candidateIds[$candidate['candidate_id']])
                || !is_string($candidate['title'] ?? null)
                || $candidate['title'] === ''
                || strlen($candidate['title']) > 200
                || preg_match('/[\x00-\x1f\x7f]/', $candidate['title'])
                || !is_array($candidate['evidence_refs'] ?? null)
                || !array_is_list($candidate['evidence_refs'])
                || count($candidate['evidence_refs']) > 20
                || !is_array($candidate['quality_flags'] ?? null)
                || !array_is_list($candidate['quality_flags'])
                || count($candidate['quality_flags']) > 32
                || (($candidate['stock_reported'] ?? null) !== null
                    && !self::boundedInteger($candidate['stock_reported'], 0, 1000000))
            ) {
                return false;
            }
            $candidateIds[$candidate['candidate_id']] = true;
            foreach ($candidate['evidence_refs'] as $reference) {
                if (!is_string($reference) || !preg_match('/\Asha256:[0-9a-f]{64}\z/D', $reference)) {
                    return false;
                }
            }
            foreach ($candidate['quality_flags'] as $flag) {
                if (!is_string($flag) || !preg_match('/\A[a-z0-9-]{1,64}\z/D', $flag)) {
                    return false;
                }
            }
            if (!self::validEconomics($candidate['economics'] ?? null)) {
                return false;
            }
        }
        $portfolio = $summary['portfolio'] ?? null;
        if (
            !is_array($portfolio)
            || array_diff(['status', 'selected_product_refs', 'direct_spend_minor',
                'worst_case_loss_minor', 'spend_authorized', 'woo_mutation',
                'evidence_validated'], array_keys($portfolio)) !== []
            || array_diff(array_keys($portfolio), ['status', 'selected_product_refs',
                'direct_spend_minor', 'worst_case_loss_minor', 'spend_authorized',
                'woo_mutation', 'evidence_validated']) !== []
            || !in_array($portfolio['status'] ?? null,
                ['blocked-by-assumptions', 'portfolio-review-ready', 'no-selection'], true)
            || !is_array($portfolio['selected_product_refs'] ?? null)
            || !array_is_list($portfolio['selected_product_refs'])
            || count($portfolio['selected_product_refs']) > 20
            || !self::boundedInteger($portfolio['direct_spend_minor'] ?? null, 0, 100000000000000)
            || !self::boundedInteger($portfolio['worst_case_loss_minor'] ?? null, 0, 100000000000000)
            || ($portfolio['spend_authorized'] ?? null) !== false
            || ($portfolio['woo_mutation'] ?? null) !== false
            || ($portfolio['evidence_validated'] ?? null) !== false
        ) {
            return false;
        }
        foreach ($portfolio['selected_product_refs'] as $reference) {
            if (!is_string($reference) || !preg_match('/\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\z/D', $reference)) {
                return false;
            }
        }
        return true;
    }

    private static function validEconomics(mixed $economics): bool
    {
        $keys = [
            'status', 'reasons', 'max_cac_minor', 'scenarios', 'currency',
            'assumption_ref', 'spend_authorized', 'woo_mutation',
        ];
        if (
            !is_array($economics)
            || array_diff($keys, array_keys($economics)) !== []
            || array_diff(array_keys($economics), $keys) !== []
            || !in_array($economics['status'] ?? null, ['blocked-by-assumptions', 'scenario-review-ready'], true)
            || !is_array($economics['reasons'] ?? null)
            || !array_is_list($economics['reasons'])
            || count($economics['reasons']) > 20
            || (($economics['max_cac_minor'] ?? null) !== null
                && !self::boundedInteger($economics['max_cac_minor'], 0, 1000000000000))
            || ($economics['currency'] ?? null) !== 'COP'
            || (($economics['assumption_ref'] ?? null) !== null
                && (!is_string($economics['assumption_ref'])
                    || !preg_match('/\A[A-Za-z0-9._-]{1,128}\z/D', $economics['assumption_ref'])))
            || !is_array($economics['scenarios'] ?? null)
            || !in_array(count($economics['scenarios']), [0, 2], true)
            || ($economics['spend_authorized'] ?? null) !== false
            || ($economics['woo_mutation'] ?? null) !== false
        ) {
            return false;
        }
        foreach ($economics['reasons'] as $reason) {
            if (!is_string($reason) || !preg_match('/\A[a-z0-9:-]{1,100}\z/D', $reason)) {
                return false;
            }
        }
        if ($economics['scenarios'] === []) {
            return $economics['status'] === 'blocked-by-assumptions'
                && $economics['max_cac_minor'] === null;
        }
        if (array_diff(['base', 'stress'], array_keys($economics['scenarios'])) !== []
            || array_diff(array_keys($economics['scenarios']), ['base', 'stress']) !== []) {
            return false;
        }
        $scenarioKeys = [
            'max_break_even_cpa_minor', 'max_target_cpa_minor',
            'expected_net_test_floor_minor', 'planned_ad_spend_minor',
            'worst_case_test_loss_minor', 'status',
        ];
        $targets = [];
        foreach (['base', 'stress'] as $name) {
            $scenario = $economics['scenarios'][$name];
            if (
                !is_array($scenario)
                || array_diff($scenarioKeys, array_keys($scenario)) !== []
                || array_diff(array_keys($scenario), $scenarioKeys) !== []
                || !in_array($scenario['status'] ?? null, ['blocked-by-assumptions', 'scenario-review-ready'], true)
                || (($scenario['max_break_even_cpa_minor'] ?? null) !== null
                    && !self::boundedInteger($scenario['max_break_even_cpa_minor'], 0, 1000000000000))
                || (($scenario['max_target_cpa_minor'] ?? null) !== null
                    && !self::boundedInteger($scenario['max_target_cpa_minor'], 0, 1000000000000))
                || !is_int($scenario['expected_net_test_floor_minor'] ?? null)
                || abs($scenario['expected_net_test_floor_minor']) > 100000000000000000
                || !self::boundedInteger($scenario['planned_ad_spend_minor'] ?? null, 0, 100000000000000)
                || !self::boundedInteger($scenario['worst_case_test_loss_minor'] ?? null, 0, 100000000000000)
            ) {
                return false;
            }
            $targets[] = $scenario['max_target_cpa_minor'];
        }
        $expectedMaxCac = is_int($targets[0]) && is_int($targets[1])
            ? min($targets[0], $targets[1])
            : null;
        return $economics['max_cac_minor'] === $expectedMaxCac;
    }

    public static function storeReport(array $report): bool
    {
        if (!function_exists('update_option')) {
            return false;
        }
        $review = [
            'run_id' => $report['run_id'],
            'input_digest' => $report['input_digest'],
            'state' => 'pending',
            'reviewer_user_id' => null,
            'reviewed_at' => null,
        ];
        update_option(self::REPORT_OPTION, $report, false);
        update_option(self::REVIEW_OPTION, $review, false);
        return get_option(self::REPORT_OPTION) === $report;
    }

    public function addMenu(): void
    {
        add_menu_page(
            esc_html__('Bakatá Agents', 'bakata-agent-dashboard'),
            esc_html__('Bakatá Agents', 'bakata-agent-dashboard'),
            'manage_options',
            'bakata-bba-dashboard',
            [$this, 'render'],
            'dashicons-chart-line',
            59
        );
    }

    public function importPost(): void
    {
        if (!current_user_can('manage_options')) {
            wp_die(esc_html__('No autorizado.', 'bakata-agent-dashboard'), '', ['response' => 403]);
        }
        check_admin_referer('bakata_bba_import', 'bakata_bba_nonce');
        $file = $_FILES['bba_report'] ?? null;
        if (!is_array($file) || ($file['error'] ?? UPLOAD_ERR_NO_FILE) !== UPLOAD_ERR_OK
            || !isset($file['tmp_name']) || !is_uploaded_file($file['tmp_name'])
            || ($file['size'] ?? self::MAX_BYTES + 1) > self::MAX_BYTES) {
            $this->redirect('invalid_upload');
        }
        $raw = file_get_contents($file['tmp_name']);
        $report = is_string($raw) ? self::validateReport($raw) : null;
        if ($report === null || !self::storeReport($report)) {
            $this->redirect('invalid_report');
        }
        $this->redirect('imported');
    }

    public function reviewPost(): void
    {
        if (!current_user_can('manage_options')) {
            wp_die(esc_html__('No autorizado.', 'bakata-agent-dashboard'), '', ['response' => 403]);
        }
        check_admin_referer('bakata_bba_review', 'bakata_bba_nonce');
        $report = get_option(self::REPORT_OPTION, []);
        $runId = sanitize_text_field(wp_unslash($_POST['run_id'] ?? ''));
        $digest = sanitize_text_field(wp_unslash($_POST['input_digest'] ?? ''));
        $action = sanitize_key(wp_unslash($_POST['review_action'] ?? ''));
        if (
            !is_array($report)
            || $runId !== ($report['run_id'] ?? null)
            || $digest !== ($report['input_digest'] ?? null)
            || !in_array($action, ['reviewed', 'rejected'], true)
            || !function_exists('update_option')
        ) {
            $this->redirect('stale_review');
        }
        update_option(self::REVIEW_OPTION, [
            'run_id' => $runId,
            'input_digest' => $digest,
            'state' => $action,
            'reviewer_user_id' => get_current_user_id(),
            'reviewed_at' => gmdate('c'),
            'effect' => 'record-only-no-commercial-action',
        ], false);
        $this->redirect('review_saved');
    }

    public function render(): void
    {
        if (!current_user_can('manage_options')) {
            wp_die(esc_html__('No autorizado.', 'bakata-agent-dashboard'), '', ['response' => 403]);
        }
        $report = get_option(self::REPORT_OPTION, null);
        $review = get_option(self::REVIEW_OPTION, null);
        $woo = $this->readOnlyWooStatus();
        echo '<div class="wrap"><h1>' . esc_html__('Bakatá Agents — QA', 'bakata-agent-dashboard') . '</h1>';
        echo '<p>' . esc_html__('Panel de solo lectura. No publica productos, no cambia precios, no crea campañas ni modifica pedidos.', 'bakata-agent-dashboard') . '</p>';
        $this->notice();
        echo '<h2>' . esc_html__('WooCommerce QA', 'bakata-agent-dashboard') . '</h2>';
        echo '<p>' . esc_html($woo['status']) . '</p>';
        if ($woo['sample_count'] !== null) {
            echo '<p>' . esc_html(sprintf(
                __('Muestra de hasta %1$d productos obtenida mediante WooCommerce CRUD; no se guardaron IDs ni se hicieron escrituras.', 'bakata-agent-dashboard'),
                $woo['sample_count']
            )) . '</p>';
        }
        echo '<h2>' . esc_html__('Importar informe BBA', 'bakata-agent-dashboard') . '</h2>';
        echo '<form method="post" enctype="multipart/form-data" action="' . esc_url(admin_url('admin-post.php')) . '">';
        echo '<input type="hidden" name="action" value="bakata_bba_import">';
        wp_nonce_field('bakata_bba_import', 'bakata_bba_nonce');
        echo '<input type="file" name="bba_report" accept="application/json,.json" required>';
        echo '<p class="description">' . esc_html__('Máximo 128 KiB. Se aceptan únicamente informes sintéticos BBA v1 con 12 roles, IDs de modelo autorizados y sin acciones comerciales.', 'bakata-agent-dashboard') . '</p>';
        submit_button(__('Validar e importar proyección', 'bakata-agent-dashboard'));
        echo '</form>';
        if (!is_array($report)) {
            echo '<p>' . esc_html__('Aún no hay un informe importado.', 'bakata-agent-dashboard') . '</p></div>';
            return;
        }
        echo '<h2>' . esc_html__('Última corrida sintética', 'bakata-agent-dashboard') . '</h2>';
        echo '<dl>';
        $this->definition(__('Run ID', 'bakata-agent-dashboard'), $report['run_id']);
        $this->definition(__('Estado', 'bakata-agent-dashboard'), $report['status']);
        $this->definition(__('Digest de entrada', 'bakata-agent-dashboard'), $report['input_digest']);
        $this->definition(__('Agentes completados', 'bakata-agent-dashboard'), (string) $report['completed_agent_count'] . ' / 12');
        $this->definition(__('Solicitudes Bedrock', 'bakata-agent-dashboard'), (string) $report['usage']['request_count']);
        $this->definition(__('Herramientas', 'bakata-agent-dashboard'), (string) $report['usage']['tool_call_count']);
        $this->definition(__('Tokens entrada / salida / total', 'bakata-agent-dashboard'), implode(' / ', [
            (string) $report['usage']['input_tokens'],
            (string) $report['usage']['output_tokens'],
            (string) $report['usage']['total_tokens'],
        ]));
        $this->definition(__('Memoria persistente', 'bakata-agent-dashboard'), $report['persistence_status'] ?? 'desconocida');
        $this->definition(__('Exportación S3', 'bakata-agent-dashboard'), $report['s3_export_status'] ?? 'no indicada');
        if (isset($report['source_snapshot'])) {
            $snapshot = $report['source_snapshot'];
            $this->definition(
                __('Snapshot BIF', 'bakata-agent-dashboard'),
                $snapshot['kind'] . ' · sha256:' . $snapshot['sha256']
            );
            if ($snapshot['kind'] === 's3-versioned') {
                $this->definition(__('Versión de entrada S3', 'bakata-agent-dashboard'), $snapshot['version_id']);
            }
        }
        if (isset($report['s3_result_version_id'])) {
            $this->definition(__('Versión del informe S3', 'bakata-agent-dashboard'), $report['s3_result_version_id']);
        }
        echo '</dl>';
        echo '<p><strong>' . esc_html__('Aprobación humana requerida; ninguna aprobación en este panel ejecuta acciones comerciales.', 'bakata-agent-dashboard') . '</strong></p>';
        $this->renderReview($report, $review);
        echo '<h3>' . esc_html__('Cálculo determinista IC-01 (supuestos explícitos)', 'bakata-agent-dashboard') . '</h3>';
        echo '<p>' . esc_html__('Modo sintético; estos escenarios no son costos, demanda, stock actual ni autorización de gasto.', 'bakata-agent-dashboard') . '</p>';
        echo '<table class="widefat striped"><thead><tr><th>' . esc_html__('Candidato', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Estado económico', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Supuesto', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('CAC máximo conservador (COP)', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Utilidad neta base / estrés (COP)', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Pérdida de estrés (COP)', 'bakata-agent-dashboard') . '</th></tr></thead><tbody>';
        foreach ($report['decision_summary']['candidates'] as $candidate) {
            $economics = $candidate['economics'];
            $base = $economics['scenarios']['base']['expected_net_test_floor_minor'] ?? null;
            $stress = $economics['scenarios']['stress']['expected_net_test_floor_minor'] ?? null;
            $loss = $economics['scenarios']['stress']['worst_case_test_loss_minor'] ?? null;
            echo '<tr><td>' . esc_html($candidate['title'] . ' (' . $candidate['candidate_id'] . ')') . '</td><td>' . esc_html($economics['status']) . '</td><td>' . esc_html($economics['assumption_ref'] ?? 'no disponible') . '</td><td>' . esc_html($economics['max_cac_minor'] === null ? 'no calculable' : (string) $economics['max_cac_minor']) . '</td><td>' . esc_html($base === null || $stress === null ? 'no calculable' : (string) $base . ' / ' . (string) $stress) . '</td><td>' . esc_html($loss === null ? 'no calculable' : (string) $loss) . '</td></tr>';
        }
        echo '</tbody></table>';
        echo '<h3>' . esc_html__('Trazabilidad y consumo por agente', 'bakata-agent-dashboard') . '</h3>';
        echo '<table class="widefat striped"><thead><tr><th>' . esc_html__('Agente', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Modelo', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Estado', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Solicitudes / herramientas', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Tokens entrada / salida', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Request IDs / error', 'bakata-agent-dashboard') . '</th></tr></thead><tbody>';
        foreach ($report['telemetry'] as $event) {
            $trace = implode(', ', $event['request_ids']);
            if (isset($event['error_code'])) {
                $trace .= ($trace === '' ? '' : ' · ') . $event['error_code'];
            }
            echo '<tr><td>' . esc_html($event['agent_id']) . '</td><td>' . esc_html($event['model_id']) . '</td><td>' . esc_html($event['status']) . '</td><td>' . esc_html((string) $event['request_count'] . ' / ' . (string) $event['tool_call_count']) . '</td><td>' . esc_html((string) $event['input_tokens'] . ' / ' . (string) $event['output_tokens']) . '</td><td>' . esc_html($trace) . '</td></tr>';
        }
        echo '</tbody></table>';
        echo '<table class="widefat striped"><thead><tr><th>' . esc_html__('Agente', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Estado', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Resumen', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Desconocidos', 'bakata-agent-dashboard') . '</th></tr></thead><tbody>';
        foreach ($report['reports'] as $row) {
            echo '<tr><td>' . esc_html($row['agent_id']) . '</td><td>' . esc_html($row['status']) . '</td><td>' . esc_html($row['summary']) . '</td><td>' . esc_html(implode(', ', $row['unknowns'])) . '</td></tr>';
        }
        echo '</tbody></table></div>';
    }

    private static function boundedInteger(mixed $value, int $min, int $max): bool
    {
        return is_int($value) && $value >= $min && $value <= $max;
    }

    private function readOnlyWooStatus(): array
    {
        if (!function_exists('wc_get_products')) {
            return ['status' => __('WooCommerce CRUD no disponible.', 'bakata-agent-dashboard'), 'sample_count' => null];
        }
        try {
            $ids = wc_get_products([
                'limit' => 20,
                'status' => ['publish', 'draft'],
                'return' => 'ids',
            ]);
        } catch (\Throwable) {
            return ['status' => __('WooCommerce CRUD respondió con error; no se hicieron escrituras.', 'bakata-agent-dashboard'), 'sample_count' => null];
        }
        return [
            'status' => __('WooCommerce CRUD disponible; BBA mantiene modo de solo lectura.', 'bakata-agent-dashboard'),
            'sample_count' => is_array($ids) ? count($ids) : null,
        ];
    }

    private function renderReview(array $report, mixed $review): void
    {
        $current = is_array($review)
            && ($review['run_id'] ?? null) === $report['run_id']
            && ($review['input_digest'] ?? null) === $report['input_digest']
            ? ($review['state'] ?? 'pending')
            : 'pending';
        echo '<h3>' . esc_html__('Revisión humana del informe', 'bakata-agent-dashboard') . '</h3>';
        echo '<p>' . esc_html__('Estado: ' . $current . '. Marcar revisado solo registra lectura/aprobación de revisión; no autoriza publicación, precios, anuncios, mensajes ni fulfillment.', 'bakata-agent-dashboard') . '</p>';
        echo '<form method="post" action="' . esc_url(admin_url('admin-post.php')) . '">';
        echo '<input type="hidden" name="action" value="bakata_bba_review">';
        echo '<input type="hidden" name="run_id" value="' . esc_attr($report['run_id']) . '">';
        echo '<input type="hidden" name="input_digest" value="' . esc_attr($report['input_digest']) . '">';
        wp_nonce_field('bakata_bba_review', 'bakata_bba_nonce');
        echo '<button class="button button-primary" name="review_action" value="reviewed">' . esc_html__('Marcar informe revisado', 'bakata-agent-dashboard') . '</button> ';
        echo '<button class="button" name="review_action" value="rejected">' . esc_html__('Rechazar recomendación', 'bakata-agent-dashboard') . '</button>';
        echo '</form>';
    }

    private function definition(string $label, string $value): void
    {
        echo '<dt><strong>' . esc_html($label) . '</strong></dt><dd>' . esc_html($value) . '</dd>';
    }

    private function notice(): void
    {
        $code = sanitize_key(wp_unslash($_GET['bba_notice'] ?? ''));
        $messages = [
            'imported' => __('Informe sintético validado e importado.', 'bakata-agent-dashboard'),
            'invalid_upload' => __('No se pudo leer el archivo; verifique el límite de tamaño.', 'bakata-agent-dashboard'),
            'invalid_report' => __('El informe no cumple el contrato BBA seguro.', 'bakata-agent-dashboard'),
            'stale_review' => __('La revisión corresponde a un informe anterior o los datos no coinciden.', 'bakata-agent-dashboard'),
            'review_saved' => __('La decisión de revisión quedó registrada; no se ejecutó ninguna acción comercial.', 'bakata-agent-dashboard'),
        ];
        if (isset($messages[$code])) {
            echo '<div class="notice notice-info"><p>' . esc_html($messages[$code]) . '</p></div>';
        }
    }

    private function redirect(string $notice): never
    {
        wp_safe_redirect(add_query_arg([
            'page' => 'bakata-bba-dashboard',
            'bba_notice' => sanitize_key($notice),
        ], admin_url('admin.php')));
        exit;
    }
}
