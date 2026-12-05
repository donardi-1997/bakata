<?php
defined('ABSPATH') || exit;

// The QA Guard still requires the sandbox gate, a valid nonce/session, and an
// allowlisted synthetic cart item before it permits a batched cart removal.
if (wp_get_environment_type() === 'staging'
    && !defined('BQI_QA_ENABLE_CART_REMOVE_BATCH')) {
    define('BQI_QA_ENABLE_CART_REMOVE_BATCH', true);
}
