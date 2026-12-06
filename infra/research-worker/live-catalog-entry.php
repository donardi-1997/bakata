<?php
// WP-CLI eval-file evaluates source with a leading closing PHP tag.
// Do not declare strict_types here: PHP requires it to be first in the
// compilation unit. The required implementation retains strict_types.
defined('ABSPATH') || exit(1);
if (!defined('WP_CLI') || WP_CLI !== true) { exit(1); }
require '/opt/bakata/live-catalog-page.php';
