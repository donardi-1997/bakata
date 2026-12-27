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

/**
 * Sales mode. Off unless the sales vhost of nginx (bakata-prod-sales.conf) says so: it sets the Forwarded
 * header to this exact value on every request it proxies. Every other vhost drops the header (Forwarded ""),
 * so a visitor can never send it, and without it nothing below changes. Closing the store is switching the
 * vhost; there is no second state to forget.
 */
const BAKATA_MVP_SALES_SIGNAL = 'bakata-sales=open-v1';

function bakata_mvp_sales_open(): bool {
    $signal = $_SERVER['HTTP_FORWARDED'] ?? null;
    return is_string($signal) && $signal === BAKATA_MVP_SALES_SIGNAL;
}

/**
 * The WhatsApp webhook is the one route Meta calls, in every mode: GET for its verification and POST for the
 * messages. The route checks the verify token and the signature of each request by itself. Exact method and exact
 * route, never a prefix: any other spelling, method or route stays closed.
 */
const BAKATA_MVP_WEBHOOK_ROUTE = '/bakata-bcc/v1/webhook';

function bakata_mvp_webhook_pair_allowed($method, $route): bool {
    return is_string($method) && is_string($route)
        && in_array($method, ['GET', 'POST'], true) && $route === BAKATA_MVP_WEBHOOK_ROUTE;
}

/** Whether the request being authenticated is the webhook, read before WordPress dispatches it. */
function bakata_mvp_webhook_request(): bool {
    $wp = $GLOBALS['wp'] ?? null;
    $route = is_object($wp) && is_array($wp->query_vars ?? null) ? ($wp->query_vars['rest_route'] ?? null) : null;
    return bakata_mvp_webhook_pair_allowed($_SERVER['REQUEST_METHOD'] ?? null, $route);
}

/**
 * Second check, on the final method and route: a request that came in as the webhook is dispatched only as the
 * webhook, even if a method override or a rewritten route turns it into something else.
 */
function bakata_mvp_webhook_pre_dispatch($result, $server, $request) {
    if (($GLOBALS['bakata_mvp_webhook_open'] ?? false) === true
        && !bakata_mvp_webhook_pair_allowed($request->get_method(), $request->get_route())) {
        return new WP_Error('bakata_webhook_only', 'Acceso no autorizado.', ['status' => 403]);
    }
    return $result;
}
add_filter('rest_pre_dispatch', 'bakata_mvp_webhook_pre_dispatch', PHP_INT_MIN, 3);

/**
 * Exact pairs of method and Store API route that a guest needs to buy, each proven by a browser trace
 * (docs/open-sales.md). The block checkout sends PUT as a POST with X-HTTP-Method-Override; WordPress hands this
 * filter the final method.
 */
function bakata_mvp_sales_routes(): array {
    return [
        'POST /wc/store/v1/cart/update-item',
        'POST /wc/store/v1/batch',
        'POST /wc/store/v1/checkout',
        'PUT /wc/store/v1/checkout',
    ];
}

/** The only routes a batch may carry. */
function bakata_mvp_sales_batch_routes(): array {
    return [
        '/wc/store/v1/cart/remove-item',
        '/wc/store/v1/cart/update-customer',
        '/wc/store/v1/cart/extensions',
        '/wc/store/v1/cart/select-shipping-rate',
    ];
}

/**
 * WordPress matches routes without regard to case, so the same route in another case is the same route;
 * anything that is not exactly an entry (trailing slash, encoding, query) is not allowed. Never by prefix.
 */
function bakata_mvp_sales_pair_allowed($method, $route): bool {
    return is_string($method) && is_string($route)
        && in_array($method . ' ' . strtolower($route), bakata_mvp_sales_routes(), true);
}

/** Item by item: a batch may only carry cart routes, by POST, with no query string. */
function bakata_mvp_sales_batch_allowed($items): bool {
    if (!is_array($items) || !$items || count($items) > 25 || !array_is_list($items)) {
        return false;
    }
    foreach ($items as $item) {
        if (!is_array($item) || !is_string($item['path'] ?? null)
            || (array_key_exists('method', $item) && $item['method'] !== 'POST')
            || !in_array(strtolower($item['path']), bakata_mvp_sales_batch_routes(), true)) {
            return false;
        }
    }
    return true;
}

/**
 * WordPress serves each item of a batch with its own dispatch, which comes back through this filter. Those inner
 * requests are allowed only after the batch that carries them passed the item-by-item check in this same request.
 */
function bakata_mvp_sales_pre_dispatch($result, $server, $request) {
    // Only what came in as the exact webhook (flag set by the authentication filter) and is still the webhook.
    if (($GLOBALS['bakata_mvp_webhook_open'] ?? false) === true
        && bakata_mvp_webhook_pair_allowed($request->get_method(), $request->get_route())) {
        return $result;
    }
    if (!bakata_mvp_sales_open() || (is_user_logged_in() && current_user_can('manage_options'))) {
        return $result;
    }
    $method = $request->get_method();
    $route = $request->get_route();
    $allowed = bakata_mvp_sales_pair_allowed($method, $route);
    if ($allowed && strtolower($route) === '/wc/store/v1/batch') {
        $allowed = bakata_mvp_sales_batch_allowed($request->get_param('requests'));
        $GLOBALS['bakata_mvp_sales_batch_checked'] = $allowed;
    } elseif (!$allowed && ($GLOBALS['bakata_mvp_sales_batch_checked'] ?? false) === true) {
        $allowed = $method === 'POST' && is_string($route)
            && in_array(strtolower($route), bakata_mvp_sales_batch_routes(), true);
    }
    return $allowed ? $result : new WP_Error('bakata_sales_route_closed',
        'Acceso no autorizado.', ['status' => 403]);
}
add_filter('rest_pre_dispatch', 'bakata_mvp_sales_pre_dispatch', PHP_INT_MIN, 3);

/**
 * WordPress reads its routing variables (rest_route, wc-api, p, s, post_type, ...) from the form body as well as the URL,
 * and nginx only checks the URL. In sales mode a guest's form carries none of them, in any spelling PHP turns into
 * such a name (this reads the keys PHP already normalized, urlencoded or multipart): without this, rest_route in a
 * cart form would reach the checkout route through the page rate limit, and wc-api would pick any callback.
 */
function bakata_mvp_sales_query_vars($vars) {
    if (bakata_mvp_sales_open() && $_POST && !(is_user_logged_in() && current_user_can('manage_options'))
        && array_intersect_key($_POST, array_flip(array_merge((array) $vars, ['rest_route', 'wc-api', 'wc-ajax'])))) {
        wp_die('Acceso no autorizado.', '', ['response' => 403]);
    }
    return $vars;
}
add_filter('query_vars', 'bakata_mvp_sales_query_vars', PHP_INT_MAX);

function bakata_mvp_rest_guard($result) {
    if (is_wp_error($result)) {
        return $result;
    }
    if (!is_user_logged_in() || !current_user_can('manage_options')) {
        // The webhook is open in every mode; the pre-dispatch filter above checks the final method and route.
        if (bakata_mvp_webhook_request()) {
            $GLOBALS['bakata_mvp_webhook_open'] = true;
            return $result;
        }
        // In sales mode the route filter above decides; otherwise REST stays closed.
        if (bakata_mvp_sales_open()) {
            return $result;
        }
        return new WP_Error('bakata_prelaunch_admin_required',
            'Acceso administrativo requerido.', ['status' => 403]);
    }
    return $result;
}
add_filter('rest_authentication_errors', 'bakata_mvp_rest_guard', PHP_INT_MAX);
add_filter('wp_is_application_passwords_available', '__return_false', PHP_INT_MAX);
