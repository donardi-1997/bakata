#!/usr/bin/env bash
set -euo pipefail
source /usr/local/lib/bqi/bqi-qa-ops-lib.sh
bqi_require_host
bqi_acquire_lock
if [[ ! -f /var/lib/bqi/site-ready ]]; then
  echo 'Initial QA bootstrap is incomplete; no ready site state exists. Retaining EBS and powering off safely.'
  bqi_compose stop --timeout 30 wordpress db || true
  sync
  systemctl poweroff
  exit 0
fi
bqi_backup_locked
bqi_compose stop --timeout 30 wordpress db
sync
systemctl poweroff
