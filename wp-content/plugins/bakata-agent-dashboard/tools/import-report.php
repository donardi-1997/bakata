<?php
declare(strict_types=1);

if (PHP_SAPI !== 'cli' || $argc !== 2) {
    fwrite(STDERR, "Usage: php import-report.php PRIVATE_REPORT.json\n");
    exit(2);
}

$reportPath = realpath($argv[1]);
$wpLoad = realpath(dirname(__DIR__, 4) . '/wp-load.php');
if ($reportPath === false || $wpLoad === false || !is_file($reportPath)) {
    fwrite(STDERR, "BBA report import preflight failed.\n");
    exit(1);
}
$fileSize = filesize($reportPath);
if (!is_int($fileSize) || $fileSize < 1 || $fileSize > 131072) {
    fwrite(STDERR, "BBA report import size rejected.\n");
    exit(1);
}

require_once $wpLoad;
require_once dirname(__DIR__) . '/includes/Dashboard.php';
$raw = file_get_contents($reportPath);
$report = is_string($raw)
    ? \Bakata\AgentDashboard\Dashboard::validateReport($raw)
    : null;
if ($report === null || !\Bakata\AgentDashboard\Dashboard::storeReport($report)) {
    fwrite(STDERR, "BBA report import contract rejected.\n");
    exit(1);
}
fwrite(STDOUT, "BBA synthetic report imported; no commercial action executed.\n");
