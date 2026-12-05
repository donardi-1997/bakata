# Hosted-only BTH worker coordination. Parent uses job control (set -m).
active_workers=()
worker_start() {
  (
    set +m
    trap - EXIT
    trap 'exit 143' TERM
    trap 'exit 130' INT
    relay_pids=()
    trap 'worker_cleanup' EXIT
    "$@"
  ) &
  active_workers+=("$!")
}
worker_cleanup() {
  local rc=$?
  trap - EXIT ERR
  set +e
  for pid in "${relay_pids[@]}"; do
    kill "$pid" 2>/dev/null
    wait "$pid" 2>/dev/null
  done
  exit "$rc"
}
worker_join() {
  local rc=0 pid
  for pid in "${active_workers[@]}"; do
    if wait "$pid"; then :; else rc=1; fi
  done
  active_workers=()
  return "$rc"
}
worker_abort() {
  local pid
  for pid in "${active_workers[@]}"; do kill -TERM -- "-$pid" 2>/dev/null || true; done
  for pid in "${active_workers[@]}"; do wait "$pid" 2>/dev/null || true; done
  active_workers=()
}
pair() {
  worker_start "$1"
  if [[ $BTH_MODE == parallel ]]; then
    worker_start "$2"
    worker_join
  else
    worker_join
    worker_start "$2"
    worker_join
  fi
}
