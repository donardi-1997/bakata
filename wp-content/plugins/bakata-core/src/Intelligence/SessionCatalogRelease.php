<?php
declare(strict_types=1);

namespace Bakata\Core\Intelligence;

defined('ABSPATH') || exit;

/**
 * Compatibility handoff for an existing, reviewed session reader only.
 * The release contains code, never a provider grant or a checkpoint migration.
 * Deployment still requires the normal target, backup and checkpoint gates.
 */
final class SessionCatalogRelease {
    private const LEGACY_DIGESTS=[
        'a3879e2c608200195f74e3fe65f3dff7cfdeed88d331e79fdb12a2cd554064f1', // #658
        '9a0c1695127c279cb6f57c1ac1a0c42bfe426d6914e14a853170ae5e3169ad6e', // #659
    ];
    private const HOOKS=[
        'wp_ajax_bakata_session_catalog_pilot'=>'ajax',
        'admin_footer'=>'footer',
    ];

    public static function register(): bool {
        // Do not create a reader or authorization on a previously unconfigured host.
        if (!defined('WPMU_PLUGIN_DIR')||!class_exists('BakataSessionCatalogPilot',false)) return false;
        $path=WPMU_PLUGIN_DIR.'/bakata-session-catalog-pilot.php';
        $legacy=new \ReflectionClass('BakataSessionCatalogPilot');
        if (is_link($path)||!is_file($path)||realpath($path)!==$legacy->getFileName()) return false;
        $digest=hash_file('sha256',$path);
        if (!is_string($digest)||!in_array($digest,self::LEGACY_DIGESTS,true)) return false;
        // Do not mix an unknown registration scheme or two competing AJAX handlers.
        $registered=true;
        foreach (self::HOOKS as $hook=>$method) {
            if (has_action($hook,['BakataReleaseSessionCatalogPilot',$method])!==10
                ||has_action($hook,['BakataSessionCatalogPilot',$method])!==false) $registered=false;
        }
        if ($registered) return true;
        foreach (self::HOOKS as $hook=>$method) {
            if (has_action($hook,['BakataSessionCatalogPilot',$method])!==10
                ||has_action($hook,['BakataReleaseSessionCatalogPilot',$method])!==false) return false;
        }
        require_once __DIR__.'/SessionCatalogPilot.php';
        $removed=[];
        foreach (self::HOOKS as $hook=>$method) {
            if (!remove_action($hook,['BakataSessionCatalogPilot',$method],10)) {
                foreach ($removed as $oldHook=>$oldMethod) add_action($oldHook,['BakataSessionCatalogPilot',$oldMethod],10);
                return false;
            }
            $removed[$hook]=$method;
        }
        foreach (self::HOOKS as $hook=>$method) add_action($hook,['BakataReleaseSessionCatalogPilot',$method],10);
        return true;
    }
}
