<?php
/**
 * Plugin Name: Bakatá Agent Dashboard
 * Description: Read-only QA report and human-review panel for BBA.
 * Version: 0.1.0
 * Requires PHP: 8.1
 */
declare(strict_types=1);

if (!defined('ABSPATH')) {
    exit;
}

require_once __DIR__ . '/includes/Dashboard.php';

if (function_exists('add_action')) {
    (new \Bakata\AgentDashboard\Dashboard())->register();
}
