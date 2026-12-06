<?php
declare(strict_types=1);

namespace Bakata\AgentDashboard;

final class Dashboard
{
    public const REPORT_OPTION = 'bakata_bba_latest_report_v1';
    public const REVIEW_OPTION = 'bakata_bba_latest_review_v1';
    public const HISTORY_OPTION = 'bakata_bba_report_history_v1';
    private const MAX_BYTES = 131072;
    private const MAX_HISTORY_ENTRIES = 5000;
    private const MAX_FULL_REPORTS = 30;
    private const MAX_HISTORY_BYTES = 4194304;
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
        'runtime_trace',
    ];

    public function register(): void
    {
        add_action('admin_menu', [$this, 'addMenu']);
        add_action('admin_enqueue_scripts', [$this, 'enqueueStyles']);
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
            $legacyRowKeys = $expectedRowKeys;
            $newRowKeys = array_values(array_diff($expectedRowKeys, ['unknowns']));
            $newRowKeys = array_merge($newRowKeys, ['facts', 'hypotheses', 'missing_data']);
            if (
                !is_array($row)
                || (!self::sameKeys($rowKeys, $legacyRowKeys)
                    && !self::sameKeys($rowKeys, $newRowKeys))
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
                || count($row['evidence_refs']) > 20
            ) {
                return null;
            }
            $usesLegacyUnknowns = !array_key_exists('missing_data', $row);
            $missingData = $usesLegacyUnknowns ? ($row['unknowns'] ?? null) : $row['missing_data'];
            $missingDataLimit = $usesLegacyUnknowns ? 20 : 4;
            if (
                !is_array($missingData)
                || !array_is_list($missingData)
                || count($missingData) > $missingDataLimit
            ) {
                return null;
            }
            $facts = $row['facts'] ?? [];
            $hypotheses = $row['hypotheses'] ?? [];
            if (
                !is_array($facts) || !array_is_list($facts) || count($facts) > 4
                || !is_array($hypotheses) || !array_is_list($hypotheses) || count($hypotheses) > 4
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
            foreach ($missingData as $unknown) {
                if (!is_string($unknown) || strlen($unknown) > 160) {
                    return null;
                }
            }
            foreach ([$facts, $hypotheses] as $claims) {
                foreach ($claims as $claim) {
                    if (
                        !is_array($claim)
                        || !self::sameKeys(array_keys($claim), ['statement', 'evidence_refs'])
                        || !is_string($claim['statement'] ?? null)
                        || $claim['statement'] === ''
                        || strlen($claim['statement']) > 160
                        || preg_match('/[\x00-\x1f\x7f]/', $claim['statement'])
                        || !is_array($claim['evidence_refs'] ?? null)
                        || !array_is_list($claim['evidence_refs'])
                        || count($claim['evidence_refs']) < 1
                        || count($claim['evidence_refs']) > 3
                    ) {
                        return null;
                    }
                    foreach ($claim['evidence_refs'] as $reference) {
                        if (
                            !is_string($reference)
                            || !in_array($reference, $row['evidence_refs'], true)
                            || !preg_match('/\Asha256:[0-9a-f]{64}\z/D', $reference)
                        ) {
                            return null;
                        }
                        $agentEvidenceRefs[] = $reference;
                    }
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
                'error_code', 'checkpoint_status', 'model_ids', 'fallback_count',
                'fallback_errors', 'retry_count',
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
            if (isset($event['elapsed_ms'])
                && !self::boundedInteger($event['elapsed_ms'], 0, 180000)) {
                return null;
            }
            if (isset($event['usage_uncertain']) && !is_bool($event['usage_uncertain'])) {
                return null;
            }
            if (isset($event['model_ids'])) {
                if (
                    !is_array($event['model_ids'])
                    || !array_is_list($event['model_ids'])
                    || count($event['model_ids']) > 2
                    || count(array_unique($event['model_ids'])) !== count($event['model_ids'])
                ) {
                    return null;
                }
                foreach ($event['model_ids'] as $modelId) {
                    if (!in_array($modelId, self::MODEL_IDS, true)) {
                        return null;
                    }
                }
            }
            if (isset($event['fallback_count'])
                && !self::boundedInteger($event['fallback_count'], 0, 1)) {
                return null;
            }
            if (isset($event['retry_count'])
                && !self::boundedInteger($event['retry_count'], 0, 1)) {
                return null;
            }
            if (isset($event['fallback_errors'])) {
                if (
                    !is_array($event['fallback_errors'])
                    || !array_is_list($event['fallback_errors'])
                    || count($event['fallback_errors']) > 1
                ) {
                    return null;
                }
                foreach ($event['fallback_errors'] as $fallbackError) {
                    if (!is_string($fallbackError)
                        || !preg_match('/\A[A-Za-z0-9._-]{1,80}\z/D', $fallbackError)) {
                        return null;
                    }
                }
            }
        }
        if (isset($report['runtime_trace'])) {
            $trace = $report['runtime_trace'];
            if (
                !is_array($trace)
                || !self::sameKeys(array_keys($trace), [
                    'trigger_kind', 'scheduled_time', 'invocation_id', 'attempt',
                    'resumed', 'elapsed_ms', 'error_count', 'fallback_count',
                    'uncertain_agent_count',
                ])
                || !in_array($trace['trigger_kind'] ?? null, ['manual', 'scheduled'], true)
                || !is_int($trace['attempt'] ?? null)
                || $trace['attempt'] < 1 || $trace['attempt'] > 3
                || !is_bool($trace['resumed'] ?? null)
                || !self::boundedInteger($trace['elapsed_ms'] ?? null, 0, 900000)
                || !self::boundedInteger($trace['error_count'] ?? null, 0, 12)
                || !self::boundedInteger($trace['fallback_count'] ?? null, 0, 12)
                || !self::boundedInteger($trace['uncertain_agent_count'] ?? null, 0, 12)
                || ($trace['trigger_kind'] === 'manual' && ($trace['scheduled_time'] ?? null) !== null)
                || ($trace['trigger_kind'] === 'scheduled'
                    && (!is_string($trace['scheduled_time'] ?? null)
                        || !preg_match('/\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\z/D', $trace['scheduled_time'])))
                || (($trace['invocation_id'] ?? null) !== null
                    && (!is_string($trace['invocation_id'])
                        || !preg_match('/\A[A-Za-z0-9-]{1,128}\z/D', $trace['invocation_id'])))
            ) {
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
        if (!function_exists('update_option') || !function_exists('get_option')) {
            return false;
        }
        if (!self::validStoredReport($report)) {
            return false;
        }
        if (!self::acquireHistoryLock()) {
            return false;
        }

        try {
            $history = self::readHistory();
            if ($history === null) {
                return false;
            }
            $runId = $report['run_id'];
            $existing = $history[$runId] ?? null;
            if (is_array($existing)
                && ($existing['archive']['input_digest'] ?? $existing['report']['input_digest'] ?? null)
                    !== $report['input_digest']) {
                return false;
            }
            $review = is_array($existing) ? $existing['review'] : self::pendingReview($report);
            $history[$runId] = [
                'report' => $report,
                'archive' => null,
                'review' => $review,
                'decisions' => is_array($existing) ? $existing['decisions'] : [],
                'imported_at' => is_array($existing) ? $existing['imported_at'] : gmdate('c'),
            ];
            $history = self::boundHistory($history, $runId);
            if ($history === null) {
                return false;
            }

            // Save the audit/history record before updating the compatibility
            // "latest" options. A failed capacity check never discards a review.
            update_option(self::HISTORY_OPTION, $history, false);
            if (get_option(self::HISTORY_OPTION) !== $history) {
                return false;
            }
            update_option(self::REPORT_OPTION, $report, false);
            update_option(self::REVIEW_OPTION, $review, false);
            return get_option(self::REPORT_OPTION) === $report
                && get_option(self::REVIEW_OPTION) === $review;
        } finally {
            self::releaseHistoryLock();
        }
    }

    /**
     * Return reports with their independent human-review decisions.
     *
     * The legacy latest-report options are imported into the history view on
     * read so existing QA state remains visible after upgrading the plugin.
     *
     * @return array<string,array<string,mixed>>
     */
    public static function reportHistory(): array
    {
        if (!self::acquireHistoryLock()) {
            return [];
        }
        try {
            $history = self::readHistory();
            if ($history === null) {
                return [];
            }
            if (get_option(self::HISTORY_OPTION, null) !== $history) {
                update_option(self::HISTORY_OPTION, $history, false);
            }
            return get_option(self::HISTORY_OPTION) === $history ? $history : [];
        } finally {
            self::releaseHistoryLock();
        }
    }

    private static function historyLockName(): string
    {
        global $wpdb;
        $prefix = isset($wpdb->prefix) ? (string) $wpdb->prefix : 'wordpress';
        return 'bakata-bba-' . substr(hash('sha256', $prefix), 0, 32);
    }

    /**
     * Serialize report imports, legacy migration and human-review writes.
     * MySQL/MariaDB releases this connection-scoped advisory lock on failure.
     */
    private static function acquireHistoryLock(): bool
    {
        global $wpdb;
        if (!isset($wpdb)) {
            return true;
        }
        if (!is_object($wpdb) || !method_exists($wpdb, 'prepare') || !method_exists($wpdb, 'get_var')) {
            return false;
        }
        $lockName = self::historyLockName();
        $statement = $wpdb->prepare('SELECT GET_LOCK(%s, %d)', $lockName, 3);
        return (string) $wpdb->get_var($statement) === '1';
    }

    private static function releaseHistoryLock(): void
    {
        global $wpdb;
        if (!isset($wpdb) || !is_object($wpdb)
            || !method_exists($wpdb, 'prepare') || !method_exists($wpdb, 'get_var')) {
            return;
        }
        $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)', self::historyLockName()));
    }

    /** @return array<string,mixed>|null */
    private static function readHistory(): ?array
    {
        $history = get_option(self::HISTORY_OPTION, []);
        if (!is_array($history) || count($history) > self::MAX_HISTORY_ENTRIES) {
            return null;
        }
        foreach ($history as $runId => $entry) {
            if (!is_string($runId) || !self::validHistoryEntry($runId, $entry)) {
                return null;
            }
        }

        $legacyReport = get_option(self::REPORT_OPTION, null);
        if (is_array($legacyReport) && self::validStoredReport($legacyReport)) {
            $runId = $legacyReport['run_id'];
            if (!isset($history[$runId])) {
                $legacyReview = get_option(self::REVIEW_OPTION, null);
                $history[$runId] = [
                    'report' => $legacyReport,
                    'archive' => null,
                    'review' => self::validReview($legacyReport, $legacyReview)
                        ? $legacyReview
                        : self::pendingReview($legacyReport),
                    'decisions' => is_array($legacyReview)
                        && in_array($legacyReview['state'] ?? null, ['reviewed', 'rejected'], true)
                        && self::validReview($legacyReport, $legacyReview)
                        ? [$legacyReview]
                        : [],
                    'imported_at' => gmdate('c'),
                ];
            }
        }
        return $history;
    }

    private static function validStoredReport(array $report): bool
    {
        try {
            $raw = json_encode($report, JSON_THROW_ON_ERROR | JSON_INVALID_UTF8_SUBSTITUTE);
        } catch (\JsonException) {
            return false;
        }
        return is_string($raw) && self::validateReport($raw) !== null;
    }

    private static function pendingReview(array $report): array
    {
        return [
            'run_id' => $report['run_id'],
            'input_digest' => $report['input_digest'],
            'state' => 'pending',
            'reviewer_user_id' => null,
            'reviewed_at' => null,
        ];
    }

    private static function validReview(array $report, mixed $review): bool
    {
        if (!is_array($review)
            || ($review['run_id'] ?? null) !== $report['run_id']
            || ($review['input_digest'] ?? null) !== $report['input_digest']
            || !in_array($review['state'] ?? null, ['pending', 'reviewed', 'rejected'], true)
            || !array_key_exists('reviewer_user_id', $review)
            || !array_key_exists('reviewed_at', $review)
            || array_diff(array_keys($review), [
                'run_id', 'input_digest', 'state', 'reviewer_user_id', 'reviewed_at', 'effect',
            ]) !== []) {
            return false;
        }
        if ($review['state'] === 'pending') {
            return $review['reviewer_user_id'] === null
                && $review['reviewed_at'] === null
                && !isset($review['effect']);
        }
        return is_int($review['reviewer_user_id'])
            && $review['reviewer_user_id'] > 0
            && is_string($review['reviewed_at'])
            && strlen($review['reviewed_at']) <= 40
            && ($review['effect'] ?? null) === 'record-only-no-commercial-action';
    }

    private static function validHistoryEntry(string $runId, mixed $entry): bool
    {
        if (!preg_match('/\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\z/D', $runId)
            || !is_array($entry)
            || array_diff(['report', 'archive', 'review', 'decisions', 'imported_at'], array_keys($entry)) !== []
            || array_diff(array_keys($entry), ['report', 'archive', 'review', 'decisions', 'imported_at']) !== []
            || !is_array($entry['review'])
            || !is_array($entry['decisions'])
            || !array_is_list($entry['decisions'])
            || count($entry['decisions']) > 100
            || !is_string($entry['imported_at'])
            || strlen($entry['imported_at']) > 40) {
            return false;
        }
        foreach ($entry['decisions'] as $decision) {
            if (!self::validReview(
                ['run_id' => $runId, 'input_digest' => $entry['archive']['input_digest']
                    ?? $entry['report']['input_digest'] ?? null],
                $decision
            ) || ($decision['state'] ?? null) === 'pending') {
                return false;
            }
        }
        if ($entry['review']['state'] === 'pending' && $entry['decisions'] !== []) {
            return false;
        }
        if ($entry['review']['state'] !== 'pending'
            && ($entry['decisions'] === []
                || end($entry['decisions']) !== $entry['review'])) {
            return false;
        }

        if (is_array($entry['report'])) {
            $report = $entry['report'];
            return $entry['archive'] === null
                && ($report['run_id'] ?? null) === $runId
                && self::validStoredReport($report)
                && self::validReview($report, $entry['review']);
        }

        $archive = $entry['archive'];
        return $entry['report'] === null
            && is_array($archive)
            && array_diff([
                'run_id', 'input_digest', 'mode', 'status', 'completed_agent_count',
                's3_result_ref', 's3_result_version_id',
            ], array_keys($archive)) === []
            && array_diff(array_keys($archive), [
                'run_id', 'input_digest', 'mode', 'status', 'completed_agent_count',
                's3_result_ref', 's3_result_version_id',
            ]) === []
            && ($archive['run_id'] ?? null) === $runId
            && is_string($archive['input_digest'] ?? null)
            && preg_match('/\A[0-9a-f]{64}\z/D', $archive['input_digest'])
            && ($archive['mode'] ?? null) === 'synthetic'
            && in_array($archive['status'] ?? null, ['completed', 'partial', 'blocked'], true)
            && self::boundedInteger($archive['completed_agent_count'] ?? null, 0, 12)
            && (($archive['s3_result_ref'] ?? null) === null
                || (is_string($archive['s3_result_ref'])
                    && preg_match('/\Aruns\/qa\/[A-Za-z0-9._:-]{1,128}\/result\.json\z/D', $archive['s3_result_ref'])))
            && (($archive['s3_result_version_id'] ?? null) === null
                || (is_string($archive['s3_result_version_id'])
                    && strlen($archive['s3_result_version_id']) <= 1024
                    && !preg_match('/[\x00-\x1f\x7f]/', $archive['s3_result_version_id'])))
            && self::validReview($archive, $entry['review'])
            && $entry['review']['state'] !== 'pending';
    }

    /**
     * Bound WordPress option growth without deleting pending reviews or human
     * decisions. Old reviewed reports are compacted to an audit summary; the
     * versioned S3 result remains the full report when available.
     *
     * @return array<string,array<string,mixed>>|null
     */
    private static function boundHistory(array $history, string $protectedRunId): ?array
    {
        if (count($history) > self::MAX_HISTORY_ENTRIES) {
            return null;
        }
        while (true) {
            $encoded = json_encode($history, JSON_THROW_ON_ERROR | JSON_INVALID_UTF8_SUBSTITUTE);
            $fullReports = 0;
            foreach ($history as $entry) {
                if (is_array($entry['report'] ?? null)) {
                    $fullReports++;
                }
            }
            if (strlen($encoded) <= self::MAX_HISTORY_BYTES
                && $fullReports <= self::MAX_FULL_REPORTS) {
                return $history;
            }

            $compacted = false;
            foreach ($history as $runId => &$entry) {
                if ($runId === $protectedRunId
                    || !is_array($entry['report'] ?? null)
                    || ($entry['review']['state'] ?? null) === 'pending') {
                    continue;
                }
                $report = $entry['report'];
                $entry['archive'] = [
                    'run_id' => $report['run_id'],
                    'input_digest' => $report['input_digest'],
                    'mode' => $report['mode'],
                    'status' => $report['status'],
                    'completed_agent_count' => $report['completed_agent_count'],
                    's3_result_ref' => $report['s3_result_ref'] ?? null,
                    's3_result_version_id' => $report['s3_result_version_id'] ?? null,
                ];
                $entry['report'] = null;
                $compacted = true;
                break;
            }
            unset($entry);
            if (!$compacted) {
                return null;
            }
        }
    }

    public function enqueueStyles(string $hook): void
    {
        if ($hook !== 'toplevel_page_bakata-bba-dashboard' || !current_user_can('manage_options')) return;
        wp_enqueue_style('bakata-agent-monitor', plugins_url('assets/monitor.css', dirname(__DIR__) . '/bakata-agent-dashboard.php'), [], (string) filemtime(dirname(__DIR__) . '/assets/monitor.css'));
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
        $runId = sanitize_text_field(wp_unslash($_POST['run_id'] ?? ''));
        $digest = sanitize_text_field(wp_unslash($_POST['input_digest'] ?? ''));
        $action = sanitize_key(wp_unslash($_POST['review_action'] ?? ''));
        if (!self::acquireHistoryLock()) {
            $this->redirect('review_busy');
        }
        $notice = 'review_saved';
        try {
            $history = self::readHistory();
            $entry = is_array($history) ? ($history[$runId] ?? null) : null;
            $report = is_array($entry) ? ($entry['report'] ?? null) : null;
            if (
                !is_array($report)
                || $runId !== ($report['run_id'] ?? null)
                || $digest !== ($report['input_digest'] ?? null)
                || ($entry['review']['state'] ?? null) !== 'pending'
                || !in_array($action, ['reviewed', 'rejected'], true)
                || !function_exists('update_option')
            ) {
                $notice = 'stale_review';
            } else {
                $review = [
                    'run_id' => $runId,
                    'input_digest' => $digest,
                    'state' => $action,
                    'reviewer_user_id' => get_current_user_id(),
                    'reviewed_at' => gmdate('c'),
                    'effect' => 'record-only-no-commercial-action',
                ];
                $history[$runId]['review'] = $review;
                $history[$runId]['decisions'][] = $review;
                update_option(self::HISTORY_OPTION, $history, false);
                if (get_option(self::HISTORY_OPTION) !== $history) {
                    $notice = 'review_save_failed';
                } else {
                    $latestReport = get_option(self::REPORT_OPTION, null);
                    if (is_array($latestReport) && ($latestReport['run_id'] ?? null) === $runId) {
                        update_option(self::REVIEW_OPTION, $review, false);
                    }
                }
            }
        } finally {
            self::releaseHistoryLock();
        }
        $this->redirect($notice);
    }

    /** Counts imported records, never running AWS jobs. */
    public static function historySummary(array $history): array
    {
        $out = ['total'=>count($history),'pending'=>0,'reviewed'=>0,'rejected'=>0,'completed'=>0,'partial'=>0,'blocked'=>0];
        foreach ($history as $entry) {
            $review=$entry['review']['state'];
            $status=$entry['report']['status']??$entry['archive']['status'];
            if (in_array($review,['pending','reviewed','rejected'],true)) ++$out[$review];
            if (in_array($status,['completed','partial','blocked'],true)) ++$out[$status];
        }
        return $out;
    }

    public static function filterHistory(array $history,string $review,string $status): array
    {
        return array_filter($history,static fn($entry)=>($review===''||$entry['review']['state']===$review)&&($status===''||($entry['report']['status']??$entry['archive']['status'])===$status));
    }

    private static function query(string $key): string
    {
        return isset($_GET[$key])&&is_string($_GET[$key])?sanitize_key(wp_unslash($_GET[$key])):'';
    }

    private function monitorSummary(array $history,?array $report): void
    {
        $summary=self::historySummary($history);
        echo '<section class="bk-am-card" aria-label="Resumen del monitor"><h2>Monitor de agentes</h2><p>Historial local de informes sintéticos. No confirma ejecuciones activas, disponibilidad de AWS ni estado del scheduler.</p><div class="bk-am-kpis">';
        foreach (['Informes registrados'=>$summary['total'],'Pendientes de revisión'=>$summary['pending'],'Ejecuciones parciales o bloqueadas'=>$summary['partial']+$summary['blocked']] as $label=>$value) {
            echo '<div><span>'.esc_html($label).'</span><strong>'.esc_html((string)$value).'</strong></div>';
        }
        echo '</div>';
        if ($report!==null) {
            $usage=$report['usage'];
            echo '<h3>Último informe disponible</h3><p><code>'.esc_html($report['run_id']).'</code> · '.esc_html($report['status']).'</p><div class="bk-am-kpis">';
            foreach (['Agentes completados'=>$report['completed_agent_count'].' / 12','Solicitudes Bedrock'=>$usage['request_count'].' / '.$usage['max_request_count'],'Tokens registrados'=>number_format($usage['total_tokens'],0,',','.'),'Costo AWS'=>'Sin conciliar'] as $label=>$value) {
                echo '<div><span>'.esc_html($label).'</span><strong>'.esc_html((string)$value).'</strong></div>';
            }
            echo '</div>';
            if (isset($report['runtime_trace'])) {
                $trace=$report['runtime_trace'];
                echo '<p>Origen: '.esc_html($trace['trigger_kind']).' · Intento '.esc_html((string)$trace['attempt']).' · Duración '.esc_html((string)$trace['elapsed_ms']).' ms · Errores '.esc_html((string)$trace['error_count']).' · Uso incierto '.esc_html((string)$trace['uncertain_agent_count']).'</p>';
            }
            echo '<h3>Estado registrado por agente</h3><div class="bk-am-agents">';
            $telemetry=[];foreach($report['telemetry'] as $event)$telemetry[$event['agent_id']]=$event;
            $names=['product_hunter'=>'Exploración de productos','market'=>'Mercado','supplier'=>'Proveedor','financial_controller'=>'Finanzas','pricing'=>'Precios','growth'=>'Crecimiento','creative'=>'Creatividades','ads'=>'Publicidad','inventory'=>'Inventario','operations'=>'Operaciones','customer_experience'=>'Experiencia de cliente','director'=>'Dirección'];
            foreach ($report['reports'] as $row) {
                $event=$telemetry[$row['agent_id']]??null;
                $blocked=$row['runtime_status']==='blocked';
                echo '<article class="bk-am-agent'.($blocked?' is-blocked':'').'"><h4>'.esc_html($names[$row['agent_id']]??$row['agent_id']).'</h4><p><strong>'.($blocked?'Bloqueado':'Completado').'</strong> · '.esc_html($row['status']).'</p><p>'.esc_html($event===null?'Sin telemetría':$event['model_id']).'</p>';
                if($event!==null) echo '<p>'.esc_html((string)$event['request_count']).' solicitudes · '.esc_html((string)$event['total_tokens']).' tokens'.(isset($event['error_code'])?' · '.esc_html($event['error_code']):'').(($event['usage_uncertain']??false)?' · Uso incierto':'').'</p>';
                echo '<details><summary>Resumen y siguiente paso</summary><p>'.esc_html($row['summary']).'</p><p>'.esc_html($row['recommendation']).'</p></details></article>';
            }
            echo '</div>';
        }
        echo '</section>';
    }

    public function render(): void
    {
        if (!current_user_can('manage_options')) {
            wp_die(esc_html__('No autorizado.', 'bakata-agent-dashboard'), '', ['response' => 403]);
        }
        $history = self::reportHistory();
        $report = get_option(self::REPORT_OPTION, null);
        if (!is_array($report) || !isset($history[$report['run_id'] ?? ''])) {
            $report = null;
            foreach (array_reverse($history) as $entry) {
                if (is_array($entry['report'] ?? null)) {
                    $report = $entry['report'];
                    break;
                }
            }
        }
        $woo = $this->readOnlyWooStatus();
        echo '<div class="wrap bk-am"><header class="bk-am-header"><p>BAKATÁ INTELLIGENCE · MONITOR</p><h1>' . esc_html__('Bakatá Agents — QA', 'bakata-agent-dashboard') . '</h1></header>';
        echo '<p>' . esc_html__('Panel de solo lectura. No publica productos, no cambia precios, no crea campañas ni modifica pedidos.', 'bakata-agent-dashboard') . '</p>';
        $this->notice();
        if (class_exists(\Bakata\Core\Intelligence\AdminPanel::class)) echo '<p><a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-intelligence')).'">Volver a Intelligence</a></p>';
        $this->monitorSummary($history,$report);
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
        if ($history === []) {
            echo '<p>' . esc_html__('Aún no hay un informe importado.', 'bakata-agent-dashboard') . '</p></div>';
            return;
        }
        $review=self::query('bba_review');$status=self::query('bba_status');
        if(!in_array($review,['pending','reviewed','rejected'],true))$review='';
        if(!in_array($status,['completed','partial','blocked'],true))$status='';
        $filtered=self::filterHistory($history,$review,$status);
        echo '<form class="bk-am-card bk-am-filter" method="get" action="'.esc_url(admin_url('admin.php')).'"><input type="hidden" name="page" value="bakata-bba-dashboard">';
        foreach (['bba_review'=>['Revisión humana',$review,['pending'=>'Pendiente','reviewed'=>'Revisado','rejected'=>'Rechazado']],'bba_status'=>['Ejecución',$status,['completed'=>'Completada','partial'=>'Parcial','blocked'=>'Bloqueada']]] as $key=>[$label,$value,$choices]) {
            echo '<label>'.esc_html($label).' <select name="'.esc_attr($key).'"><option value="">Todos</option>';
            foreach($choices as $option=>$text) echo '<option value="'.esc_attr($option).'"'.($value===$option?' selected':'').'>'.esc_html($text).'</option>';
            echo '</select></label>';
        }
        echo '<button type="submit" class="button">Filtrar historial</button> <a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-bba-dashboard')).'">Limpiar</a></form>';
        $page=isset($_GET['bba_page'])&&is_string($_GET['bba_page'])&&ctype_digit($_GET['bba_page'])?(int)$_GET['bba_page']:1;
        $pages=max(1,(int)ceil(count($filtered)/25));$page=max(1,min($pages,$page));
        $slice=array_slice(array_reverse($filtered,true),($page-1)*25,25,true);
        echo '<p>Coincidencias: '.esc_html((string)count($filtered)).' de '.esc_html((string)count($history)).' · Página '.esc_html((string)$page).' de '.esc_html((string)$pages).'</p>';
        $this->renderHistory(array_reverse($slice,true));
        echo '<nav class="bk-am-pagination" aria-label="Paginación de informes">';
        foreach(['Anterior'=>$page-1,'Siguiente'=>$page+1] as $label=>$target) if($target>=1&&$target<=$pages) {
            $url=admin_url('admin.php?'.http_build_query(['page'=>'bakata-bba-dashboard','bba_review'=>$review,'bba_status'=>$status,'bba_page'=>$target]));
            echo '<a class="button" href="'.esc_url($url).'">'.esc_html($label).'</a> ';
        }
        echo '</nav>';
        if (!is_array($report)) {
            echo '<p>' . esc_html__('Los informes recientes están archivados; las decisiones humanas y referencias de evidencia se conservan en el historial.', 'bakata-agent-dashboard') . '</p></div>';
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
        if (isset($report['s3_result_ref'])) {
            $this->definition(__('Objeto del informe S3', 'bakata-agent-dashboard'), $report['s3_result_ref']);
        }
        echo '</dl>';
        echo '<p><strong>' . esc_html__('Aprobación humana requerida; ninguna aprobación en este panel ejecuta acciones comerciales.', 'bakata-agent-dashboard') . '</strong></p>';
        echo '<h3>' . esc_html__('Cálculo determinista IC-01 (supuestos explícitos)', 'bakata-agent-dashboard') . '</h3>';
        echo '<p>' . esc_html__('Modo sintético; estos escenarios no son costos, demanda, stock actual ni autorización de gasto.', 'bakata-agent-dashboard') . '</p>';
        echo '<div class="bk-am-table-scroll" role="region" aria-label="Tabla de informes" tabindex="0"><table class="widefat striped"><thead><tr><th>' . esc_html__('Candidato', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Estado económico', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Supuesto', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('CAC máximo conservador (COP)', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Utilidad neta base / estrés (COP)', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Pérdida de estrés (COP)', 'bakata-agent-dashboard') . '</th></tr></thead><tbody>';
        foreach ($report['decision_summary']['candidates'] as $candidate) {
            $economics = $candidate['economics'];
            $base = $economics['scenarios']['base']['expected_net_test_floor_minor'] ?? null;
            $stress = $economics['scenarios']['stress']['expected_net_test_floor_minor'] ?? null;
            $loss = $economics['scenarios']['stress']['worst_case_test_loss_minor'] ?? null;
            echo '<tr><td>' . esc_html($candidate['title'] . ' (' . $candidate['candidate_id'] . ')') . '</td><td>' . esc_html($economics['status']) . '</td><td>' . esc_html($economics['assumption_ref'] ?? 'no disponible') . '</td><td>' . esc_html($economics['max_cac_minor'] === null ? 'no calculable' : (string) $economics['max_cac_minor']) . '</td><td>' . esc_html($base === null || $stress === null ? 'no calculable' : (string) $base . ' / ' . (string) $stress) . '</td><td>' . esc_html($loss === null ? 'no calculable' : (string) $loss) . '</td></tr>';
        }
        echo '</tbody></table></div>';
        echo '<h3>' . esc_html__('Trazabilidad y consumo por agente', 'bakata-agent-dashboard') . '</h3>';
        echo '<div class="bk-am-table-scroll" role="region" aria-label="Tabla de informes" tabindex="0"><table class="widefat striped"><thead><tr><th>' . esc_html__('Agente', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Modelos / fallback', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Estado', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Solicitudes / herramientas', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Tokens entrada / salida', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Latencia / reintentos', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Request IDs / error', 'bakata-agent-dashboard') . '</th></tr></thead><tbody>';
        foreach ($report['telemetry'] as $event) {
            $trace = implode(', ', $event['request_ids']);
            if (isset($event['error_code'])) {
                $trace .= ($trace === '' ? '' : ' · ') . $event['error_code'];
            }
            $models = $event['model_ids'] ?? [$event['model_id']];
            $latency = (string) ($event['elapsed_ms'] ?? 0) . ' ms';
            $latency .= ' / ' . (string) ($event['retry_count'] ?? 0) . ' retry';
            if (($event['fallback_count'] ?? 0) > 0) {
                $latency .= ' / ' . (string) $event['fallback_count'] . ' fallback';
            }
            if (($event['usage_uncertain'] ?? false) === true) {
                $latency .= ' / uso incierto';
            }
            echo '<tr><td>' . esc_html($event['agent_id']) . '</td><td>' . esc_html(implode(', ', $models)) . '</td><td>' . esc_html($event['status']) . '</td><td>' . esc_html((string) $event['request_count'] . ' / ' . (string) $event['tool_call_count']) . '</td><td>' . esc_html((string) $event['input_tokens'] . ' / ' . (string) $event['output_tokens']) . '</td><td>' . esc_html($latency) . '</td><td>' . esc_html($trace) . '</td></tr>';
        }
        echo '</tbody></table></div>';
        echo '<div class="bk-am-table-scroll" role="region" aria-label="Tabla de informes" tabindex="0"><table class="widefat striped"><thead><tr><th>' . esc_html__('Agente', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Estado', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Resumen', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Hechos con evidencia', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Hipótesis', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Datos faltantes', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Siguiente paso (revisión humana)', 'bakata-agent-dashboard') . '</th></tr></thead><tbody>';
        foreach ($report['reports'] as $row) {
            $facts = [];
            foreach ($row['facts'] ?? [] as $claim) {
                $facts[] = $claim['statement'] . ' [' . implode(', ', $claim['evidence_refs']) . ']';
            }
            $hypotheses = [];
            foreach ($row['hypotheses'] ?? [] as $claim) {
                $hypotheses[] = $claim['statement'] . ' [' . implode(', ', $claim['evidence_refs']) . ']';
            }
            $missingData = $row['missing_data'] ?? $row['unknowns'] ?? [];
            echo '<tr><td>' . esc_html($row['agent_id']) . '</td><td>' . esc_html($row['status']) . '</td><td>' . esc_html($row['summary']) . '</td><td>' . esc_html(implode('; ', $facts)) . '</td><td>' . esc_html(implode('; ', $hypotheses)) . '</td><td>' . esc_html(implode(', ', $missingData)) . '</td><td>' . esc_html($row['recommendation']) . '</td></tr>';
        }
        echo '</tbody></table></div></div>';
    }

    private static function boundedInteger(mixed $value, int $min, int $max): bool
    {
        return is_int($value) && $value >= $min && $value <= $max;
    }

    private static function sameKeys(array $actual, array $expected): bool
    {
        return count($actual) === count($expected)
            && array_diff($actual, $expected) === []
            && array_diff($expected, $actual) === [];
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

    private function renderHistory(array $history): void
    {
        echo '<h2>' . esc_html__('Historial de informes y decisiones humanas', 'bakata-agent-dashboard') . '</h2>';
        echo '<p>' . esc_html__('Los informes pendientes no bloquean nuevas ejecuciones. Revisado o rechazado solo registra una decisión humana; nunca equivale a autorización comercial.', 'bakata-agent-dashboard') . '</p>';
        echo '<div class="bk-am-table-scroll" role="region" aria-label="Tabla de informes" tabindex="0"><table class="widefat striped"><thead><tr><th>' . esc_html__('Run ID', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Estado de ejecución', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Agentes completados', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Revisión humana', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Importado', 'bakata-agent-dashboard') . '</th><th>' . esc_html__('Acción', 'bakata-agent-dashboard') . '</th></tr></thead><tbody>';
        if (!$history) echo '<tr><td colspan="6">No hay informes para estos filtros.</td></tr>';
        foreach (array_reverse($history, true) as $runId => $entry) {
            $report = $entry['report'];
            $archive = $entry['archive'];
            $review = $entry['review'];
            $status = is_array($report) ? $report['status'] : $archive['status'];
            $completed = is_array($report)
                ? (string) $report['completed_agent_count']
                : (string) $archive['completed_agent_count'];
            echo '<tr><td>' . esc_html($runId) . '</td><td>' . esc_html($status) . '</td><td>' . esc_html($completed . ' / 12') . '</td><td>' . esc_html($review['state']) . '</td><td>' . esc_html($entry['imported_at']) . '</td><td>';
            if ($review['state'] === 'pending' && is_array($report)) {
                $this->renderReviewForm($report);
            } elseif (is_array($archive) && is_string($archive['s3_result_ref'] ?? null)) {
                echo esc_html($archive['s3_result_ref']);
                $this->renderDecisionHistory($entry['decisions']);
            } else {
                $this->renderDecisionHistory($entry['decisions']);
            }
            echo '</td></tr>';
            if (is_array($report)) {
                echo '<tr><td colspan="6"><details><summary>' . esc_html__('Ver resúmenes y recomendaciones de los 12 agentes', 'bakata-agent-dashboard') . '</summary><ul>';
                foreach ($report['reports'] as $row) {
                    echo '<li><strong>' . esc_html($row['agent_id']) . ' (' . esc_html($row['status']) . '):</strong> ' . esc_html($row['summary']) . ' — ' . esc_html($row['recommendation']) . '</li>';
                }
                echo '</ul></details></td></tr>';
            } elseif (is_array($archive)) {
                echo '<tr><td colspan="6">' . esc_html__('Informe archivado; digest: ' . $archive['input_digest']) . '</td></tr>';
            }
        }
        echo '</tbody></table></div>';
    }

    private function renderReviewForm(array $report): void
    {
        echo '<form method="post" action="' . esc_url(admin_url('admin-post.php')) . '">';
        echo '<input type="hidden" name="action" value="bakata_bba_review">';
        echo '<input type="hidden" name="run_id" value="' . esc_attr($report['run_id']) . '">';
        echo '<input type="hidden" name="input_digest" value="' . esc_attr($report['input_digest']) . '">';
        wp_nonce_field('bakata_bba_review', 'bakata_bba_nonce');
        echo '<button class="button button-primary" name="review_action" value="reviewed">' . esc_html__('Marcar informe revisado', 'bakata-agent-dashboard') . '</button> ';
        echo '<button class="button" name="review_action" value="rejected">' . esc_html__('Rechazar recomendación', 'bakata-agent-dashboard') . '</button>';
        echo '</form>';
    }

    /** @param array<int,array<string,mixed>> $decisions */
    private function renderDecisionHistory(array $decisions): void
    {
        foreach ($decisions as $decision) {
            echo '<div>' . esc_html(sprintf(
                __('%1$s · usuario %2$d · %3$s (sin autorización comercial)', 'bakata-agent-dashboard'),
                $decision['state'],
                $decision['reviewer_user_id'],
                $decision['reviewed_at']
            )) . '</div>';
        }
        if ($decisions === []) {
            echo esc_html__('Sin decisión humana registrada', 'bakata-agent-dashboard');
        }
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
            'review_save_failed' => __('No se pudo conservar la decisión de revisión; no se guardaron cambios comerciales.', 'bakata-agent-dashboard'),
            'review_saved' => __('La decisión de revisión quedó registrada; no se ejecutó ninguna acción comercial.', 'bakata-agent-dashboard'),
            'review_busy' => __('El historial está ocupado; vuelva a intentar la decisión sin repetir un cambio comercial.', 'bakata-agent-dashboard'),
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
