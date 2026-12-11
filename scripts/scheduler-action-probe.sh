#!/usr/bin/env bash
# Action Scheduler execution probe for the disposable sandbox CLI container.
# Schedules a synthetic action, runs the queue for that hook and verifies the
# callback executed and the queue is empty. Never touches provider data.
set -euo pipefail

if [[ "${BAKATA_CI_FIXTURES:-}" != 1 ]]; then
  echo 'BAKATA_CI_FIXTURES=1 is required' >&2
  exit 2
fi
host="$(wp option get home | sed -E 's#^https?://([^/:]+).*#\1#')"
if [[ "$host" != localhost && "$host" != 127.0.0.1 ]]; then
  echo "refusing to run outside a localhost sandbox: $host" >&2
  exit 2
fi

probe="bakata_ci_scheduler_probe_$$"
plugin="wp-content/mu-plugins/${probe}.php"
cleanup() {
  rm -f "$plugin" || true
  wp option delete bakata_ci_scheduler_result >/dev/null 2>&1 || true
  wp option delete bakata_ci_scheduler_action >/dev/null 2>&1 || true
  wp eval "as_unschedule_all_actions('${probe}');" >/dev/null 2>&1 || true
}
trap cleanup EXIT

mkdir -p wp-content/mu-plugins
cat > "$plugin" <<PHP
<?php
add_action('${probe}', function (\$value = 'ok') {
    update_option('bakata_ci_scheduler_result', \$value);
});
PHP

action_id="$(wp eval "\$id = as_schedule_single_action(time(), '${probe}', ['ran'], 'bakata-ci'); update_option('bakata_ci_scheduler_action', \$id); echo \$id;")"
test -n "$action_id"
wp action-scheduler run --hooks="$probe" --batch-size=1

result="$(wp option get bakata_ci_scheduler_result)"
if [[ "$result" != ran ]]; then
  echo "unexpected Action Scheduler result: $result" >&2
  exit 1
fi
next="$(wp eval "echo var_export(as_next_scheduled_action('${probe}'), true);")"
if [[ "$next" != false ]]; then
  echo "action still scheduled after run: $next" >&2
  exit 1
fi
echo "SCHEDULER_PROBE_OK action_id=$action_id result=$result"
