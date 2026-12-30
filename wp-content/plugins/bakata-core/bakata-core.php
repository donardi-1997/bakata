<?php
/**
 * Plugin Name: Bakatá Core
 * Description: Base modular para la operación comercial de Bakatá Store.
 * Version: 0.8.0
 * Requires at least: 6.6
 * Requires PHP: 8.3
 * Author: Bakatá
 * Text Domain: bakata-core
 */

declare(strict_types=1);

namespace Bakata\Core;

defined('ABSPATH') || exit;

// Spanish (Colombia) for WooCommerce, bundled because the server cannot download language packs.
require_once __DIR__ . '/src/Language/WooCommerceTranslations.php';
\Bakata\Core\Language\WooCommerceTranslations::register();

require_once __DIR__ . '/src/Commerce/CatalogProxy.php';
add_action('plugins_loaded', [\Bakata\Core\Commerce\CatalogProxy::class, 'register'], 30);
require_once __DIR__ . '/src/Commerce/MailRelay.php';
add_action('plugins_loaded', [\Bakata\Core\Commerce\MailRelay::class, 'register'], 30);

// Prelaunch only: the must-use admin guard loads first and disappears at launch.
if (\function_exists('bakata_mvp_admin_guard')) {
    require_once __DIR__ . '/src/Commerce/bakata-private-dropi-media.php';
    require_once __DIR__ . '/src/Commerce/bakata-private-dropi-media-admin.php';
}

require_once __DIR__ . '/src/Commerce/CategoryNameMapper.php';
require_once __DIR__ . '/src/Commerce/DropifyCategoryNameFilter.php';
add_action('plugins_loaded', [\Bakata\Core\Commerce\DropifyCategoryNameFilter::class, 'register'], 30);

require_once __DIR__ . '/src/WhatsApp/Contracts.php';
require_once __DIR__ . '/src/WhatsApp/DryRun.php';
require_once __DIR__ . '/src/WhatsApp/Config.php';
require_once __DIR__ . '/src/WhatsApp/Meta.php';
require_once __DIR__ . '/src/WhatsApp/Store.php';
require_once __DIR__ . '/src/WhatsApp/Media.php';
require_once __DIR__ . '/src/WhatsApp/Policy.php';
require_once __DIR__ . '/src/WhatsApp/Outbox.php';
require_once __DIR__ . '/src/WhatsApp/Commerce.php';
require_once __DIR__ . '/src/WhatsApp/Inbound.php';
require_once __DIR__ . '/src/WhatsApp/Worker.php';
require_once __DIR__ . '/src/WhatsApp/Operator.php';
require_once __DIR__ . '/src/WhatsApp/Marketing.php';
require_once __DIR__ . '/src/WhatsApp/Presenter.php';
require_once __DIR__ . '/src/WhatsApp/Inbox.php';
require_once __DIR__ . '/src/WhatsApp/AdminViews.php';
require_once __DIR__ . '/src/WhatsApp/Admin.php';
require_once __DIR__ . '/src/WhatsApp/Automation.php';
require_once __DIR__ . '/src/WhatsApp/Workflow.php';
require_once __DIR__ . '/src/WhatsApp/WorkflowAdmin.php';
require_once __DIR__ . '/src/WhatsApp/Runtime.php';
require_once __DIR__ . '/src/WhatsApp/AgentProviders.php';
require_once __DIR__ . '/src/WhatsApp/Bedrock.php';
require_once __DIR__ . '/src/WhatsApp/Control.php';
require_once __DIR__ . '/src/WhatsApp/Assist.php';
require_once __DIR__ . '/src/WhatsApp/Catalog.php';
require_once __DIR__ . '/src/WhatsApp/Shipping.php';
require_once __DIR__ . '/src/WhatsApp/Words.php';
require_once __DIR__ . '/src/WhatsApp/Shop.php';
require_once __DIR__ . '/src/WhatsApp/Meaning.php';
require_once __DIR__ . '/src/WhatsApp/Sales.php';
require_once __DIR__ . '/src/WhatsApp/Assistant.php';
require_once __DIR__ . '/src/WhatsApp/OptIn.php';
require_once __DIR__ . '/src/WhatsApp/CampaignAdmin.php';
add_action('plugins_loaded', static function (): void { if (class_exists(\Bakata\Core\WhatsApp\Admin::class)) \Bakata\Core\WhatsApp\Admin::register(); }, 30);
add_action('plugins_loaded', [\Bakata\Core\WhatsApp\Runtime::class, 'register'], 30);
add_action('plugins_loaded', [\Bakata\Core\WhatsApp\OptIn::class, 'register'], 30);
add_action('plugins_loaded', static function (): void {
    if (isset($GLOBALS['wpdb']) && class_exists(\Bakata\Core\WhatsApp\Migrator::class)) {
        (new \Bakata\Core\WhatsApp\Migrator(new \Bakata\Core\WhatsApp\WpdbDb($GLOBALS['wpdb'])))->migrate();
    }
}, 25);
add_action('rest_api_init', static function (): void {
    if (!class_exists(\Bakata\Core\WhatsApp\Rest::class) || !isset($GLOBALS['wpdb'])) return;
    $db = new \Bakata\Core\WhatsApp\WpdbDb($GLOBALS['wpdb']);
    $config = \Bakata\Core\WhatsApp\Config::fromWordPress();
    (new \Bakata\Core\WhatsApp\Migrator($db))->migrate();
    $store = new \Bakata\Core\WhatsApp\Store($db, new \Bakata\Core\WhatsApp\SystemClock(), $config);
    $policy = new \Bakata\Core\WhatsApp\Policy($store, $config, new \Bakata\Core\WhatsApp\SystemClock());
    (new \Bakata\Core\WhatsApp\Rest($config, $store, \Bakata\Core\WhatsApp\Runtime::inboundProcessor($store, $config, $policy)))->register();
});

require_once __DIR__ . '/src/Suppliers/Contracts.php';
require_once __DIR__ . '/src/Suppliers/CatalogPreview.php';
require_once __DIR__ . '/src/Pricing/PricingPreview.php';
require_once __DIR__ . '/src/Analytics/Event.php';
require_once __DIR__ . '/src/Analytics/Preview.php';
require_once __DIR__ . '/src/Analytics/Consent.php';
require_once __DIR__ . '/src/Analytics/DataLayer.php';
require_once __DIR__ . '/src/Analytics/Attribution.php';
require_once __DIR__ . '/src/Analytics/Store.php';
require_once __DIR__ . '/src/Analytics/Privacy.php';
require_once __DIR__ . '/src/Analytics/Providers.php';
require_once __DIR__ . '/src/Analytics/Adapters.php';
require_once __DIR__ . '/src/Analytics/Recommendations.php';
require_once __DIR__ . '/src/Analytics/WooTracker.php';
require_once __DIR__ . '/src/Analytics/MetaPixel.php';
require_once __DIR__ . '/src/Analytics/Runtime.php';
require_once __DIR__ . '/src/Analytics/AdminPanel.php';

require_once __DIR__ . '/src/Catalog/DraftPlanner.php';
require_once __DIR__ . '/src/Catalog/WooDraftImporter.php';
require_once __DIR__ . '/src/Inventory/InventoryPreview.php';
require_once __DIR__ . '/src/Inventory/WooInventoryPreview.php';
require_once __DIR__ . '/src/Orders/OrderPreview.php';
require_once __DIR__ . '/src/Orders/WooOrderPreview.php';
require_once __DIR__ . '/src/Orders/WooExperimentSales.php';
require_once __DIR__ . '/src/Fulfillment/FulfillmentPreview.php';
require_once __DIR__ . '/src/Webhooks/SignedEvent.php';
require_once __DIR__ . '/src/Webhooks/ReceiptLedger.php';
require_once __DIR__ . '/src/Webhooks/WebhookInbox.php';
require_once __DIR__ . '/src/Payments/MercadoPagoWebhookSignature.php';
require_once __DIR__ . '/src/Payments/MercadoPagoWebhookReceipt.php';
require_once __DIR__ . '/src/Payments/MercadoPagoWebhookWorkQueue.php';
require_once __DIR__ . '/src/Payments/MercadoPagoWebhookWorker.php';
require_once __DIR__ . '/src/Payments/MercadoPagoWebhookReceiver.php';
require_once __DIR__ . '/src/Payments/MercadoPagoWebhookRuntime.php';
require_once __DIR__ . '/src/Payments/MercadoPagoAdminGuard.php';
require_once __DIR__ . '/src/Payments/PaidAmountCheck.php';
require_once __DIR__ . '/src/Payments/PrepaidPrice.php';
require_once __DIR__ . '/src/Payments/PrepaidPriceAdmin.php';
require_once __DIR__ . '/src/Intelligence/PreviewSnapshot.php';
require_once __DIR__ . '/src/Intelligence/AdminCharts.php';
require_once __DIR__ . '/src/Intelligence/AdminPanel.php';
require_once __DIR__ . '/src/Intelligence/DraftBridge.php';
require_once __DIR__ . '/src/Intelligence/DropifyPreview.php';
require_once __DIR__ . '/src/Intelligence/DropifyDiagnostics.php';

require_once __DIR__ . '/src/Intelligence/CatalogReviewSnapshot.php';
require_once __DIR__ . '/src/Intelligence/CatalogReviewPublishedView.php';
require_once __DIR__ . '/src/Intelligence/CatalogReviewPanel.php';

require_once __DIR__ . '/src/Intelligence/ProfitabilitySnapshot.php';
require_once __DIR__ . '/src/Intelligence/ProfitabilityPublishedView.php';
require_once __DIR__ . '/src/Intelligence/ProfitabilityPanel.php';

require_once __DIR__ . '/src/Intelligence/AlertDashboardSnapshot.php';
require_once __DIR__ . '/src/Intelligence/AlertDashboardPublishedView.php';
require_once __DIR__ . '/src/Intelligence/AlertDashboardPanel.php';

require_once __DIR__ . '/src/Suppliers/ProviderHttpAccess.php';

Suppliers\ProviderHttpAccess::register();
Intelligence\AdminPanel::register();
Analytics\AdminPanel::register();
Analytics\Runtime::register();
register_activation_hook(__FILE__, [Analytics\Runtime::class, 'activate']);
register_deactivation_hook(__FILE__, [Analytics\Runtime::class, 'deactivate']);
add_action('init', [Analytics\Runtime::class, 'ensureSchedule']);
add_action(Analytics\AnalyticsPrivacy::CRON, [Analytics\Runtime::class, 'retention']);
Intelligence\CatalogReviewPanel::register();
require_once __DIR__ . '/src/Intelligence/VisibleCatalogPanel.php';
require_once __DIR__ . '/src/Intelligence/RecommendationAuthorization.php';
require_once __DIR__ . '/src/Intelligence/ObservedFunnelPublishedView.php';
require_once __DIR__ . '/src/Intelligence/RecommendationPolicyPublishedView.php';
require_once __DIR__ . '/src/Intelligence/CommercialFunnelPublishedView.php';
require_once __DIR__ . '/src/Intelligence/CustomerServiceCatalogReader.php';
Intelligence\VisibleCatalogPanel::register();
require_once __DIR__ . '/src/Intelligence/VisibleCatalogMedia.php';
add_action('plugins_loaded', [\Bakata\Core\Intelligence\VisibleCatalogMedia::class, 'register'], 30);
require_once __DIR__ . '/src/Intelligence/SessionCatalogRelease.php';
Intelligence\SessionCatalogRelease::register();
require_once __DIR__ . '/src/Intelligence/DropiCredentialPanel.php';
Intelligence\DropiCredentialPanel::register();
Intelligence\ProfitabilityPanel::register();
Intelligence\AlertDashboardPanel::register();
require_once __DIR__ . '/src/Intelligence/CommercialCenterSnapshot.php';
require_once __DIR__ . '/src/Intelligence/CommercialCenterIngest.php';
require_once __DIR__ . '/src/Intelligence/CommercialCenterPublishedView.php';
require_once __DIR__ . '/src/Intelligence/CommercialCenterPanel.php';
Intelligence\CommercialCenterPanel::register();
Intelligence\CommercialCenterIngest::register();
require_once __DIR__ . '/src/Intelligence/OperationalCenterSnapshot.php';
require_once __DIR__ . '/src/Intelligence/OperationalPublishedView.php';
require_once __DIR__ . '/src/Intelligence/OperationalCenterPanel.php';
Intelligence\OperationalCenterPanel::register();
require_once __DIR__ . '/src/Intelligence/FunnelPublishedView.php';
require_once __DIR__ . '/src/Intelligence/FunnelPanel.php';
Intelligence\FunnelPanel::register();
require_once __DIR__ . '/src/Intelligence/CommercialPrequalification.php';
require_once __DIR__ . '/src/Intelligence/CommercialPrequalificationStore.php';
Intelligence\CommercialPrequalificationStore::register();
require_once __DIR__ . '/src/Intelligence/CommercialProfitability.php';
require_once __DIR__ . '/src/Intelligence/OpportunityScore.php';
require_once __DIR__ . '/src/Intelligence/CommercialCostDeclaration.php';
require_once __DIR__ . '/src/Intelligence/CommercialStage2Store.php';
Intelligence\CommercialStage2Store::register();
require_once __DIR__ . '/src/Intelligence/Stage3MarketEvidenceContract.php';
require_once __DIR__ . '/src/Intelligence/Stage3EvidenceWorksheet.php';
Intelligence\Stage3EvidenceWorksheet::register();
require_once __DIR__ . '/src/Intelligence/ObservedMarketEvidence.php';
Intelligence\ObservedMarketEvidence::register();
require_once __DIR__ . '/src/Intelligence/ObservedResearchRequest.php';
Intelligence\ObservedResearchRequest::register();
require_once __DIR__ . '/src/Intelligence/ObservedResearchAttempt.php';
require_once __DIR__ . '/src/Intelligence/ObservedCostReview.php';
require_once __DIR__ . '/src/Intelligence/ObservedCostReviewPanel.php';
Intelligence\ObservedCostReviewPanel::register();
require_once __DIR__ . '/src/Intelligence/MarketingCenterSnapshot.php';
require_once __DIR__ . '/src/Intelligence/MarketingPublishedView.php';
require_once __DIR__ . '/src/Intelligence/MarketingCenterPanel.php';
Intelligence\MarketingCenterPanel::register();
require_once __DIR__ . '/src/Intelligence/MarketSnapshot.php';
require_once __DIR__ . '/src/Intelligence/MarketPublishedView.php';
require_once __DIR__ . '/src/Intelligence/MarketPanel.php';
Intelligence\MarketPanel::register();
require_once __DIR__ . '/src/Intelligence/MarketingPortfolioSnapshot.php';
require_once __DIR__ . '/src/Intelligence/MarketingPortfolioView.php';
require_once __DIR__ . '/src/Intelligence/MarketingPortfolioPanel.php';
Intelligence\MarketingPortfolioPanel::register();

// Export only visible catalog rows from the existing authenticated Dropify screen.
// No connector methods, token lookup, HTTP requests or catalog changes.
add_action('admin_enqueue_scripts', static function (): void {
    $page = isset($_GET['page']) && is_string($_GET['page']) ? wp_unslash($_GET['page']) : '';
    if ($page !== 'dropi-products' || !current_user_can('manage_options')) {
        return;
    }
    wp_enqueue_script('bakata-dropify-visible-export',
        plugins_url('assets/dropify-visible-export.js', __FILE__), [], '1.1.0', true);
    wp_localize_script('bakata-dropify-visible-export', 'bakataVisibleCatalog', [
        'url' => admin_url('admin-ajax.php'),
        'nonce' => wp_create_nonce('bakata_visible_catalog_save'),
        'panel' => admin_url('admin.php?page=bakata-visible-catalog'),
    ]);
});

// Product list styling: preserve WooCommerce and extension columns without modifying vendor code.
add_action('admin_enqueue_scripts', static function (string $hook): void {
    if ($hook !== 'edit.php') {
        return;
    }
    $screen = get_current_screen();
    if (!$screen || $screen->id !== 'edit-product' || $screen->post_type !== 'product') {
        return;
    }
    $css = __DIR__ . '/assets/product-list-admin.css';
    wp_enqueue_style('bakata-product-list-admin', plugins_url('assets/product-list-admin.css', __FILE__), [],
        (string) (filemtime($css) ?: '1'));
}, 100);

// Bakatá Intelligence admin styling: only on its own pages, local asset, no external requests.
add_action('admin_enqueue_scripts', static function (): void {
    $page = isset($_GET['page']) && is_string($_GET['page']) ? sanitize_key(wp_unslash($_GET['page'])) : '';
    $capability = Intelligence\AdminNavigation::capability($page);
    if ($capability === null || !current_user_can($capability)) {
        return;
    }
    $css = __DIR__ . '/assets/intelligence-admin.css';
    wp_enqueue_style('bakata-intelligence-admin', plugins_url('assets/intelligence-admin.css', __FILE__), [],
        (string) (filemtime($css) ?: '1'));
});

// Intelligence panels are server-rendered with no editor JS; drop the heaviest
// block-editor bundles on these screens only (late priority, after enqueues).
// Dequeue alone is not enough: WP still prints registered dependencies of
// queued scripts, so deregister too (dependents are skipped on these screens).
add_action('admin_enqueue_scripts', static function (): void {
    $page = isset($_GET['page']) && is_string($_GET['page']) ? sanitize_key(wp_unslash($_GET['page'])) : '';
    if (Intelligence\AdminNavigation::capability($page) === null) {
        return;
    }
    foreach (['wp-block-editor', 'wp-components', 'wp-blocks', 'wp-core-data'] as $handle) {
        wp_dequeue_script($handle);
        wp_deregister_script($handle);
    }
}, 1000);

add_action('before_woocommerce_init', static function (): void {
    if (class_exists(\Automattic\WooCommerce\Utilities\FeaturesUtil::class)) {
        \Automattic\WooCommerce\Utilities\FeaturesUtil::declare_compatibility(
            'custom_order_tables',
            __FILE__,
            true
        );
    }
});

add_action('plugins_loaded', static function (): void {
    if (!class_exists(\WooCommerce::class)) {
        add_action('admin_notices', static function (): void {
            if (current_user_can('activate_plugins')) {
                echo '<div class="notice notice-warning"><p>' .
                    esc_html__('Bakatá Core requiere WooCommerce activo.', 'bakata-core') .
                    '</p></div>';
            }
        });
        return;
    }

    // Contratos de proveedores disponibles; ningún adaptador comercial registrado.
    \Bakata\Core\Payments\MercadoPagoWebhookRuntime::register();
    \Bakata\Core\Payments\MercadoPagoAdminGuard::register();
    \Bakata\Core\Payments\PaidAmountCheck::register();
    \Bakata\Core\Payments\PrepaidPriceCart::register();
    \Bakata\Core\Payments\PrepaidPriceAdmin::register();
    do_action('bakata_core_ready');
});
