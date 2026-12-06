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
function __(string $text, mixed $domain = null): string { return $text; }
function esc_html__(string $text, mixed $domain = null): string { return htmlspecialchars($text, ENT_QUOTES); }
function esc_html(string $text): string { return htmlspecialchars($text, ENT_QUOTES); }
function esc_attr(string $text): string { return htmlspecialchars($text, ENT_QUOTES); }
function esc_url(string $text): string { return htmlspecialchars($text, ENT_QUOTES); }
function admin_url(string $path = ''): string { return 'https://qa.example/' . $path; }
function current_user_can(string $capability): bool { return true; }
function wc_get_products(array $args): array { return [101, 102]; }
function wp_nonce_field(string $action, string $name): void { echo '<input name="' . $name . '">'; }
function submit_button(string $text): void { echo '<button>' . esc_html($text) . '</button>'; }
function sanitize_key(string $value): string { return preg_replace('/[^a-z0-9_-]/', '', strtolower($value)); }
function wp_unslash(mixed $value): mixed { return $value; }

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
        'facts' => [[
            'statement' => 'The candidate is synthetic.',
            'evidence_refs' => ['sha256:' . str_repeat('a', 64)],
        ]],
        'hypotheses' => [[
            'statement' => 'Market fit requires validation.',
            'evidence_refs' => ['sha256:' . str_repeat('a', 64)],
        ]],
        'missing_data' => ['No authorized live source connected.'],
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
        'model_ids' => [$modelIds[$index]],
        'fallback_count' => 0,
        'fallback_errors' => [],
        'retry_count' => 0,
        'usage_uncertain' => false,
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
    'runtime_trace' => [
        'trigger_kind' => 'scheduled',
        'scheduled_time' => '2026-12-05T12:00:00Z',
        'invocation_id' => 'lambda-request-fixture',
        'attempt' => 2,
        'resumed' => true,
        'elapsed_ms' => 1200,
        'error_count' => 0,
        'fallback_count' => 0,
        'uncertain_agent_count' => 0,
    ],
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
$legacyReport = $report;
foreach ($legacyReport['reports'] as &$legacyRow) {
    unset($legacyRow['facts'], $legacyRow['hypotheses'], $legacyRow['missing_data']);
    $legacyRow['unknowns'] = [
        'Legacy unknown one.',
        'Legacy unknown two.',
        'Legacy unknown three.',
        'Legacy unknown four.',
        'Legacy unknown five.',
    ];
}
unset($legacyRow);
ensure(
    is_array(Dashboard::validateReport(json_encode($legacyReport, JSON_THROW_ON_ERROR))),
    'A legacy report with five unknowns must remain importable.'
);
$legacyReport['reports'][0]['unknowns'] = array_fill(0, 21, 'Legacy unknown.');
ensure(
    Dashboard::validateReport(json_encode($legacyReport, JSON_THROW_ON_ERROR)) === null,
    'Legacy reports exceeding the historical 20-unknown limit must fail closed.'
);
ensure(Dashboard::storeReport($parsed), 'Validated report should be stored with autoload disabled.');
ensure(get_option(Dashboard::REPORT_OPTION) === $report, 'Stored report projection mismatch.');
ensure(get_option(Dashboard::REVIEW_OPTION)['state'] === 'pending', 'Import must require a new human review.');
ensure(
    isset(get_option(Dashboard::HISTORY_OPTION)[$report['run_id']]),
    'First import must be added to the independent report history.'
);

// A later import must not erase or approve the earlier human decision. This
// models an authenticated reviewer decision without manufacturing approval.
$firstHistory = get_option(Dashboard::HISTORY_OPTION);
$firstHistory[$report['run_id']]['review'] = [
    'run_id' => $report['run_id'],
    'input_digest' => $report['input_digest'],
    'state' => 'reviewed',
    'reviewer_user_id' => 7,
    'reviewed_at' => '2026-12-05T10:00:00+00:00',
    'effect' => 'record-only-no-commercial-action',
];
$firstHistory[$report['run_id']]['decisions'] = [
    $firstHistory[$report['run_id']]['review'],
];
$options[Dashboard::HISTORY_OPTION] = $firstHistory;
$options[Dashboard::REVIEW_OPTION] = $firstHistory[$report['run_id']]['review'];
$secondReport = $report;
$secondReport['run_id'] = 'bba-dashboard-fixture-002';
$secondReport['input_digest'] = str_repeat('d', 64);
$secondReport['decision_summary']['input_digest'] = $secondReport['input_digest'];
foreach ($secondReport['reports'] as &$row) {
    $row['run_id'] = $secondReport['run_id'];
}
unset($row);
$secondReport['s3_result_ref'] = 'runs/qa/bba-dashboard-fixture-002/result.json';
$secondReport = Dashboard::validateReport(json_encode($secondReport, JSON_THROW_ON_ERROR));
ensure(is_array($secondReport), 'Second independent report should pass the same contract.');
ensure(Dashboard::storeReport($secondReport), 'Pending review must not block the next report import.');
$history = get_option(Dashboard::HISTORY_OPTION);
ensure(
    $history['bba-dashboard-fixture-001']['review']['state'] === 'reviewed'
        && $history['bba-dashboard-fixture-001']['review']['reviewer_user_id'] === 7
        && count($history['bba-dashboard-fixture-001']['decisions']) === 1,
    'A later run must preserve the previous reviewer decision and identity.'
);
ensure(
    $history['bba-dashboard-fixture-002']['review']['state'] === 'pending'
        && get_option(Dashboard::REVIEW_OPTION)['state'] === 'pending',
    'Every new report must remain pending until a human reviews that report.'
);
$thirdReport = $report;
$thirdReport['run_id'] = 'bba-dashboard-fixture-003';
$thirdReport['input_digest'] = str_repeat('e', 64);
$thirdReport['decision_summary']['input_digest'] = $thirdReport['input_digest'];
foreach ($thirdReport['reports'] as &$row) {
    $row['run_id'] = $thirdReport['run_id'];
}
unset($row);
$thirdReport['s3_result_ref'] = 'runs/qa/bba-dashboard-fixture-003/result.json';
$thirdReport = Dashboard::validateReport(json_encode($thirdReport, JSON_THROW_ON_ERROR));
ensure(is_array($thirdReport), 'Third independent report should pass the same contract.');
ensure(Dashboard::storeReport($thirdReport), 'Multiple pending reports must not block further imports.');
$panel = new Dashboard();
ob_start();
$panel->render();
$html = (string) ob_get_clean();
ensure(
    str_contains($html, 'Historial de informes y decisiones humanas')
        && str_contains($html, 'bba-dashboard-fixture-001')
        && str_contains($html, 'bba-dashboard-fixture-002')
        && str_contains($html, 'bba-dashboard-fixture-003')
        && str_contains($html, 'reviewed')
        && str_contains($html, 'usuario 7')
        && str_contains($html, 'pending')
        && str_contains($html, 'Hechos con evidencia')
        && str_contains($html, 'runs/qa/bba-dashboard-fixture-003/result.json')
        && str_contains($html, 'No authorized live source connected.')
        && str_contains($html, 'The candidate is synthetic.')
        && str_contains($html, 'Los informes pendientes no bloquean nuevas ejecuciones.'),
    'The panel must display prior decisions and every still-pending report.'
);
ensure(str_contains($html,'Monitor de agentes')&&str_contains($html,'Costo AWS')&&str_contains($html,'Sin conciliar')&&str_contains($html,'Estado registrado por agente'),'Monitor must display historical usage without invented cost.');
ensure(Dashboard::historySummary($history)===['total'=>2,'pending'=>1,'reviewed'=>1,'rejected'=>0,'completed'=>2,'partial'=>0,'blocked'=>0],'Review summary must count imported records.');
ensure(count(Dashboard::filterHistory($history,'reviewed','completed'))===1&&Dashboard::filterHistory($history,'rejected','')===[],'History filters must be exact.');
unset($options[Dashboard::HISTORY_OPTION]);
$migratedHistory = Dashboard::reportHistory();
ensure(
    count($migratedHistory) === 1
        && $migratedHistory['bba-dashboard-fixture-003']['review']['state'] === 'pending'
        && get_option(Dashboard::HISTORY_OPTION) === $migratedHistory,
    'Legacy latest-report state must migrate without approving its pending review.'
);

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
$bad['reports'][0]['missing_data'] = [['unsafe' => 'nested']];
ensure(Dashboard::validateReport(json_encode($bad, JSON_THROW_ON_ERROR)) === null, 'Malformed missing-data evidence must be rejected.');
$bad = $report;
$bad['reports'][0]['facts'][0]['evidence_refs'] = ['sha256:' . str_repeat('f', 64)];
ensure(Dashboard::validateReport(json_encode($bad, JSON_THROW_ON_ERROR)) === null, 'A fact must cite evidence attached to its report.');
$bad = $report;
$bad['runtime_trace']['trigger_kind'] = 'manual';
ensure(Dashboard::validateReport(json_encode($bad, JSON_THROW_ON_ERROR)) === null, 'Manual traces cannot claim a scheduled timestamp.');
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
