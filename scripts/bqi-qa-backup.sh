#!/usr/bin/env bash
set -euo pipefail
source /usr/local/lib/bqi/bqi-qa-ops-lib.sh
bqi_require_host
bqi_acquire_lock
bqi_backup_locked
