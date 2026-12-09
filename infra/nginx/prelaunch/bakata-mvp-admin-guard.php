<?php
/**
 * Plugin Name: Bakatá MVP prelaunch admin guard
 * Description: Keep anonymous admin actions and REST blocked until launch.
 */
defined('ABSPATH') || exit;

/**
 * WordPress supplies the identity and capabilities; cookies are never
 * interpreted by Nginx as authorization. Core nonces still apply.
 */
function bakata_mvp_admin_guard(): void {
    if (!is_admin() || current_user_can('manage_options')) {
        return;
    }
    global $pagenow;
    if (wp_doing_ajax() || in_array($pagenow, ['admin-post.php', 'async-upload.php'], true)
        || is_user_logged_in()) {
        wp_die('Acceso no autorizado.', '', ['response' => 403]);
    }
    auth_redirect();
    exit;
}
add_action('init', 'bakata_mvp_admin_guard', -1000);

function bakata_mvp_rest_guard($result) {
    if (is_wp_error($result)) {
        return $result;
    }
    if (!is_user_logged_in() || !current_user_can('manage_options')) {
        return new WP_Error('bakata_prelaunch_admin_required',
            'Acceso administrativo requerido.', ['status' => 403]);
    }
    return $result;
}
add_filter('rest_authentication_errors', 'bakata_mvp_rest_guard', PHP_INT_MAX);
add_filter('wp_is_application_passwords_available', '__return_false', PHP_INT_MAX);
