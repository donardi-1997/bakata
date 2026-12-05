<?php
declare(strict_types=1);

require_once __DIR__ . '/../wp-content/plugins/bakata-agent-dashboard/includes/Dashboard.php';

use Bakata\AgentDashboard\Dashboard;

$options = [];
function update_option(string $name, mixed $value, mixed $autoload = null): bool
{
    global $options;
    $options[$name] = $value;
    return true;
}
function get_option(string $name, mixed $default = false): mixed
{
    global $options;
    return $options[$name] ?? $default;
}

function ensure(bool $condition, string $message): void
{
    if (!$condition) {
        throw new RuntimeException($message);
    }
}

$agentIds = [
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
$modelIds = [
    'openai.gpt-oss-120b-1:0',
    'openai.gpt-oss-120b-1:0',
    'openai.gpt-oss-120b-1:0',
    'openai.gpt-oss-120b-1:0',
    'openai.gpt-oss-120b-1:0',
    'openai.gpt-oss-120b-1:0',
    'us.amazon.nova-2-lite-v1:0',
    'openai.gpt-oss-120b-1:0',
    'openai.gpt-oss-20b-1:0',
    'openai.gpt-oss-20b-1:0',
    'us.amazon.nova-2-lite-v1:0',
    'openai.gpt-oss-120b-1:0',
];
$reports = [];
$telemetry = [];
foreach ($agentIds as $index => $agentId) {
    $reports[] = [
        'run_id' => 'bba-dashboard-fixture-001',
        'agent_id' => $agentId,
        'status' => 'recommendation',
        'summary' => 'Synthetic test; human review required.',
        'evidence_refs' => ['sha256:' . str_repeat('a', 64)],
        'unknowns' => ['No authorized live source connected.'],
        'recommendation' => 'Do not execute a commercial action.',
        'human_approval_required' => true,
        'actions_taken' => [],
        'runtime_status' => 'completed',
    ];
    $telemetry[] = [
        'agent_id' => $agentId,
        'model_id' => $modelIds[$index],
        'status' => 'completed',
        'request_count' => 1,
        'tool_call_count' => 0,
        'input_tokens' => 100,
        'output_tokens' => 20,
        'total_tokens' => 120,
        'elapsed_ms' => 10,
        'request_ids' => ['request-fixture-' . $index],
        'cost_usd' => null,
        'cost_note' => 'Reconcile with billing.',
    ];
}
$report = [
    'schema' => 'bakata-bba-run-result-v1',
    'run_id' => 'bba-dashboard-fixture-001',
    'input_digest' => str_repeat('b', 64),
    'mode' => 'synthetic',
    'status' => 'completed',
    'agent_order' => $agentIds,
    'decision_summary' => [
        'schema' => 'bakata-bba-deterministic-decision-v1',
        'mode' => 'synthetic',
        'input_digest' => str_repeat('b', 64),
        'coverage_verified' => false,
        'commercial_authorized' => false,
        'provider_queries' => 0,
        'candidates' => [[
            'candidate_id' => 'synthetic:fixture:1',
            'title' => 'Synthetic BIF candidate',
            'evidence_refs' => ['sha256:' . str_repeat('a', 64)],
            'quality_flags' => ['acquisition-cost-unknown'],
            'stock_reported' => 12,
            'economics' => [
                'status' => 'scenario-review-ready',
                'reasons' => [],
                'max_cac_minor' => 1550000,
                'currency' => 'COP',
                'assumption_ref' => 'fixture-assumptions-v1',
                'scenarios' => [
                    'base' => [
                        'max_break_even_cpa_minor' => 2775000,
                        'max_target_cpa_minor' => 2675000,
                        'expected_net_test_floor_minor' => 12750000,
                        'planned_ad_spend_minor' => 15000000,
                        'worst_case_test_loss_minor' => 60000000,
                        'status' => 'scenario-review-ready',
                    ],
                    'stress' => [
                        'max_break_even_cpa_minor' => 1650000,
                        'max_target_cpa_minor' => 1550000,
                        'expected_net_test_floor_minor' => 1500000,
                        'planned_ad_spend_minor' => 15000000,
                        'worst_case_test_loss_minor' => 60000000,
                        'status' => 'scenario-review-ready',
                    ],
                ],
                'spend_authorized' => false,
                'woo_mutation' => false,
            ],
        ]],
        'portfolio' => [
            'status' => 'no-selection',
            'selected_product_refs' => [],
            'direct_spend_minor' => 0,
            'worst_case_loss_minor' => 0,
            'spend_authorized' => false,
            'woo_mutation' => false,
            'evidence_validated' => false,
        ],
    ],
    'completed_agent_count' => 12,
    'blocked_agents' => [],
    'reports' => $reports,
    'telemetry' => $telemetry,
    'usage' => [
        'agent_count' => 12,
        'request_count' => 12,
        'tool_call_count' => 0,
        'input_tokens' => 1200,
        'output_tokens' => 240,
        'total_tokens' => 1440,
        'max_request_count' => 36,
        'max_output_tokens_per_request' => 512,
        'model_ids' => [
            'openai.gpt-oss-120b-1:0',
            'openai.gpt-oss-20b-1:0',
            'us.amazon.nova-2-lite-v1:0',
        ],
        'cost_usd' => null,
        'cost_note' => 'Reconcile with billing.',
    ],
    'human_approval_required' => true,
    'execution_enabled' => false,
    'commercial_authorized' => false,
    'actions_taken' => [],
    'persistence_status' => 'saved',
    's3_export_status' => 'saved',
    's3_result_ref' => 'runs/qa/bba-dashboard-fixture-001/result.json',
    's3_result_version_id' => 'fixture-s3-version',
    'source_snapshot' => [
        'kind' => 's3-versioned',
        'key' => 'inputs/qa/current.json',
        'version_id' => 'fixture-input-version',
        'sha256' => str_repeat('c', 64),
    ],
];

$raw = json_encode($report, JSON_THROW_ON_ERROR);
$parsed = Dashboard::validateReport($raw);
ensure($parsed === $report, 'Valid twelve-agent report should pass contract validation.');
ensure(Dashboard::storeReport($parsed), 'Validated report should be stored with autoload disabled.');
ensure(get_option(Dashboard::REPORT_OPTION) === $report, 'Stored report projection mismatch.');
ensure(get_option(Dashboard::REVIEW_OPTION)['state'] === 'pending', 'Import must require a new human review.');

$boundedTools = $report;
foreach ($boundedTools['telemetry'] as &$event) {
    $event['tool_call_count'] = 3;
}
unset($event);
$boundedTools['usage']['tool_call_count'] = 36;
ensure(
    is_array(Dashboard::validateReport(json_encode($boundedTools, JSON_THROW_ON_ERROR))),
    'Two evidence calls and one terminal report call per agent must pass the bound.'
);
$bad = $boundedTools;
$bad['telemetry'][0]['tool_call_count'] = 4;
ensure(
    Dashboard::validateReport(json_encode($bad, JSON_THROW_ON_ERROR)) === null,
    'More than three tool calls per agent must be rejected.'
);
$bad = $boundedTools;
$bad['usage']['tool_call_count'] = 37;
ensure(
    Dashboard::validateReport(json_encode($bad, JSON_THROW_ON_ERROR)) === null,
    'More than thirty-six tool calls per run must be rejected.'
);

$bad = $report;
$bad['telemetry'][0]['model_id'] = 'openai.gpt-6-luna';
ensure(Dashboard::validateReport(json_encode($bad, JSON_THROW_ON_ERROR)) === null, 'Unapproved model must be rejected.');
$bad = $report;
$bad['reports'][0]['actions_taken'] = ['publish'];
ensure(Dashboard::validateReport(json_encode($bad, JSON_THROW_ON_ERROR)) === null, 'Commercial action claim must be rejected.');
$bad = $report;
$bad['usage']['total_tokens']++;
ensure(Dashboard::validateReport(json_encode($bad, JSON_THROW_ON_ERROR)) === null, 'Inconsistent token totals must be rejected.');
$bad = $report;
$bad['reports'][0]['unknowns'] = [['unsafe' => 'nested']];
ensure(Dashboard::validateReport(json_encode($bad, JSON_THROW_ON_ERROR)) === null, 'Malformed unknown evidence must be rejected.');
$bad = $report;
$bad['source_snapshot']['key'] = '../secret.json';
ensure(Dashboard::validateReport(json_encode($bad, JSON_THROW_ON_ERROR)) === null, 'Input reference traversal must be rejected.');
$bad = $report;
$bad['execution_enabled'] = true;
ensure(Dashboard::validateReport(json_encode($bad, JSON_THROW_ON_ERROR)) === null, 'Execution-enabled report must be rejected.');
$bad = $report;
$bad['decision_summary']['candidates'][0]['economics']['max_cac_minor'] = -1;
ensure(Dashboard::validateReport(json_encode($bad, JSON_THROW_ON_ERROR)) === null, 'Negative CAC ceiling must be rejected.');

// This immutable golden report came from the real 12-agent AWS synthetic run.
$livePath = __DIR__ . '/../docs/evidence/bba-live-acceptance-report-2026-12-05.json';
$liveRaw = file_get_contents($livePath);
ensure(is_string($liveRaw), 'Real AWS acceptance report fixture must be readable.');
$liveReport = Dashboard::validateReport($liveRaw);
ensure(is_array($liveReport), 'Real AWS acceptance report must satisfy the dashboard contract.');
ensure(
    $liveReport['run_id'] === 'bba-synthetic-full-v3-20261205T053000Z'
        && $liveReport['completed_agent_count'] === 12
        && $liveReport['usage']['request_count'] === 29
        && $liveReport['usage']['tool_call_count'] === 17
        && $liveReport['usage']['total_tokens'] === 76368,
    'Real AWS run identity and bounded usage must be retained.'
);
ensure(
    $liveReport['mode'] === 'synthetic'
        && $liveReport['commercial_authorized'] === false
        && $liveReport['execution_enabled'] === false
        && $liveReport['actions_taken'] === [],
    'Real AWS report must remain synthetic and non-executable.'
);

fwrite(STDOUT, "BBA dashboard contract tests passed: twelve-agent projection, model allowlist, evidence bounds, persistence and human-review boundary.\n");
