#!/bin/sh
# Run only inside the disposable restore drill's CLI container.
set -eu
wp core is-installed
wp plugin is-active woocommerce
wp plugin is-active bakata-core
wp theme is-active bakata
