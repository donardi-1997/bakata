#!/usr/bin/env python3
"""One bounded Action Scheduler runner for the pinned PROD runtime.

Default deny: a pending hook that is not explicitly reviewed as maintenance
blocks execution. It never cancels/retries actions, never runs WP-Cron and
never opens external HTTP. Status is aggregate-only for Control.
"""
try:
    import fcntl
except ImportError:  # Windows local tooling only; PROD is POSIX.
    fcntl = None
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

HOST = "ip-172-26-0-229"
WP = "bakata-recovery-wp-v3-20261208"
DB = "bakata-recovery-db-v3-20261208"
LOCK = Path("/run/lock/bakata-candidate-ops.lock")
FENCE = Path("/var/lib/bakata-c1-swap/access-fence")
INSTALL_MARKER = Path("/var/lib/bakata/production/installation-in-progress")
INNER_JOURNAL = Path("/var/lib/bakata-c1-swap/transaction.json")
INITIAL_JOURNAL = Path("/var/lib/bakata-c1-swap/initial-activation.json")
STATUS = Path("/var/lib/bakata/production/scheduler-status.json")
STOP = Path("/var/lib/bakata/production/scheduler.stop")
DOCKER = "/usr/bin/docker"
SCHEMA = "bakata-scheduler-status-v1"
MAX_ACTIONS = 5
MAINTENANCE = frozenset({
    "action_scheduler_run_actions_cleanup_hook",
    "action_scheduler_run_recurring_actions_schedule_hook",
    "wc_admin_daily_wrapper",
    "wc-admin_process_pending_orders_batch",
    "woocommerce_cleanup_logs",
    "woocommerce_cleanup_personal_data",
    "woocommerce_cleanup_rate_limits_wrapper",
    "woocommerce_cleanup_sessions",
    "woocommerce_geoip_updater",
    "woocommerce_refresh_order_count_cache",
    "woocommerce_refresh_product_count_cache",
    "woocommerce_tracker_send_event_wrapper",
})
# Never auto-executed here: they mutate orders or prices and need A5 review.
REVIEW_REQUIRED = frozenset({"woocommerce_cancel_unpaid_orders", "woocommerce_scheduled_sales"})

PHP = r"""
require_once '/var/www/html/wp-includes/plugin.php';
if (!defined('DISABLE_WP_CRON')) define('DISABLE_WP_CRON',true);
$blocked_http=0;$blocked_mail=0;
add_filter('pre_http_request',function()use(&$blocked_http){
 $blocked_http++;return new WP_Error('bakata_scheduler_http_blocked','Scheduler HTTP blocked');
},PHP_INT_MAX,3);
add_filter('pre_wp_mail',function()use(&$blocked_mail){
 $blocked_mail++;return true;
},PHP_INT_MAX,2);
add_filter('action_scheduler_allow_async_request_runner',fn()=>false,PHP_INT_MAX);
require '/var/www/html/wp-load.php';
global $wpdb;
$hooks=$wpdb->get_col("SELECT DISTINCT hook FROM {$wpdb->prefix}actionscheduler_actions WHERE status='pending'");
$allow=json_decode($argv[1],true);$review=json_decode($argv[2],true);
$held=array_values(array_diff($hooks,array_merge($allow,$review)));
$needs_review=array_values(array_intersect($hooks,$review));
if($held||$needs_review){
 echo json_encode(['decision'=>'policy-hold','unknown_hooks'=>count($held),
  'review_required_hooks'=>count($needs_review)]);exit(0);
}
add_filter('action_scheduler_queue_runner_batch_size',fn()=>%d);
add_filter('action_scheduler_queue_runner_concurrent_batches',fn()=>1);
add_filter('action_scheduler_queue_runner_allowed_concurrent',fn()=>1);
add_filter('action_scheduler_allow_async_request_runner',fn()=>false);
class BakataBoundedQueueRunner extends ActionScheduler_QueueRunner {
 protected function batch_limits_exceeded($processed_actions) {
  return $processed_actions >= %d || parent::batch_limits_exceeded($processed_actions);
 }
}
$processed=(new BakataBoundedQueueRunner())->run('Bakata controlled maintenance');
$store=ActionScheduler_Store::instance();
$count=static fn($status)=>(int)$store->query_actions(['status'=>$status],'count');
echo json_encode(['decision'=>'maintenance-ran','pending'=>$count('pending'),
 'past_due'=>(int)$store->query_actions(['status'=>'pending','date'=>as_get_datetime_object()],'count'),
 'failed'=>$count('failed'),'in_progress'=>$count('in-progress'),
  'complete'=>$count('complete'),'processed'=>$processed,
  'blocked_http'=>$blocked_http,'blocked_mail'=>$blocked_mail]);
""" % (MAX_ACTIONS, MAX_ACTIONS)


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def docker(*args, timeout=120, input=None):
    result = subprocess.run([DOCKER, *args], input=input, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError("docker-operation-failed")
    return result.stdout


def database():
    raw = docker("exec", WP, "sh", "-c", 'printf "%s" "${WORDPRESS_DB_NAME:-}"').decode()
    require(0 < len(raw) <= 64 and all(c.isalnum() or c == "_" for c in raw),
            "application-database-unavailable")
    return raw


def table_prefix():
    raw = docker("exec", WP, "php", "-r",
                 'define("SHORTINIT",true);require "/var/www/html/wp-load.php";echo $wpdb->prefix;').decode()
    require(0 < len(raw) <= 32 and raw.isascii()
            and all(c.isalnum() or c == "_" for c in raw), "invalid-table-prefix")
    return raw


def inventory():
    table = table_prefix() + "actionscheduler_actions"
    sql = f"""SET SESSION TRANSACTION READ ONLY;START TRANSACTION;
SELECT 'pending',hook,COUNT(*) FROM {table} WHERE status='pending' GROUP BY hook;
SELECT 'failed',hook,COUNT(*) FROM {table} WHERE status='failed' GROUP BY hook;
SELECT 'past_due',COUNT(*) FROM {table}
 WHERE status='pending' AND scheduled_date_gmt<=UTC_TIMESTAMP();
SELECT 'in_progress',COUNT(*) FROM {table} WHERE status='in-progress';
ROLLBACK;"""
    name = database()
    raw = docker("exec", "-i", DB, "sh", "-c",
                 'exec mariadb -uroot -p"$MARIADB_ROOT_PASSWORD" --batch --skip-column-names --database="$1"',
                 "scheduler-status", name, input=sql.encode()).decode()
    counts, past_due, in_progress = {"pending": {}, "failed": {}}, 0, 0
    for line in raw.splitlines():
        fields = line.split("\t")
        kind = fields[0]
        require((kind in ("past_due", "in_progress") and len(fields) == 2)
                or (kind in counts and len(fields) == 3), "invalid-inventory-row")
        count = int(fields[-1])
        require(count >= 0, "invalid-inventory-count")
        if kind == "past_due":
            past_due = count
        elif kind == "in_progress":
            in_progress = count
        else:
            counts[kind][fields[1]] = count
    return {**counts, "past_due": past_due, "in_progress": in_progress}


def decide(found):
    pending = set(found["pending"])
    held = pending - MAINTENANCE - REVIEW_REQUIRED
    review = pending & REVIEW_REQUIRED
    return ("policy-hold" if held or review else "maintenance"), len(held), len(review)


def stop_requested():
    # Any entry, including a dangling symlink, denies new execution.
    return os.path.lexists(STOP)


def latch_stop():
    if stop_requested():
        return
    descriptor = os.open(STOP, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(b"reconciliation-required\n")
        stream.flush()
        os.fsync(stream.fileno())


def outcome_unreconciled():
    """Missing/untrusted/uncertain prior state requires explicit readmission."""
    try:
        descriptor = os.open(STATUS, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == 0
                    and stat.S_IMODE(info.st_mode) == 0o600
                    and 0 < info.st_size <= 8192, "untrusted-prior-status")
            value = json.loads(stream.read(8193))
        return not (value.get("schema") == SCHEMA and value.get("host") == HOST
                    and value.get("effects_uncertain") is False
                    and value.get("decision") in ("maintenance-ran", "maintenance",
                        "policy-hold", "stopped", "skipped-lock-busy"))
    except (OSError, ValueError, TypeError, AttributeError):
        return True


def invoke(base):
    """Bound the PHP process inside Docker; uncertain effects require reconciliation."""
    # Write-ahead guard: if this publication fails, PHP is never invoked.
    publish({**base, "decision": "running", "runner_invoked": False,
             "effects_uncertain": True})
    try:
        raw = docker("exec", "--user", "33:33", WP,
                     "timeout", "--signal=TERM", "--kill-after=10s", "150s",
                     "php", "-r", PHP,
                     json.dumps(sorted(MAINTENANCE)), json.dumps(sorted(REVIEW_REQUIRED)),
                     timeout=180)
        result = json.loads(raw)
        require(result.get("decision") in ("maintenance-ran", "policy-hold"),
                "invalid-runner-result")
    except Exception:
        try:
            latch_stop()
            latched = True
        except OSError:
            latched = False
        publish({**base, "decision": "reconciliation-required",
                 "error_code": "runner-outcome-uncertain",
                 "runner_invoked": True, "effects_uncertain": True, "stop_latched": latched})
        return 2
    base.update({key: result[key] for key in
                 ("pending", "past_due", "failed", "in_progress", "complete",
                  "processed", "blocked_http", "blocked_mail") if key in result})
    base.update(decision=result["decision"], runner_invoked=result["decision"] == "maintenance-ran",
                effects_uncertain=False)
    publish(base)
    return 0


def publish(document):
    directory = STATUS.parent
    require(not directory.is_symlink() and directory.is_dir(), "unsafe-status-directory")
    descriptor, staging = tempfile.mkstemp(prefix=".scheduler-", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(staging, 0o600)
        os.replace(staging, STATUS)
        if os.name == "posix":
            directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if os.path.exists(staging):
            os.unlink(staging)


def receipt(document):
    """Contender output only: never touches the authoritative STATUS file."""
    sys.stdout.write(json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def publish_unless_locked(document):
    """Emergency path must not overwrite another run's write-ahead status."""
    try:
        descriptor = os.open(LOCK, os.O_RDWR | os.O_NOFOLLOW)
    except OSError:
        receipt(document)
        return False
    with os.fdopen(descriptor, "r+b") as lock:
        info = os.fstat(lock.fileno())
        if not (stat.S_ISREG(info.st_mode) and info.st_uid == 0
                and stat.S_IMODE(info.st_mode) == 0o600):
            receipt(document)
            return False
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            receipt(document)
            return False
        publish(document)
        return True


def release_fenced():
    if any(os.path.lexists(path) for path in
           (FENCE, INSTALL_MARKER, INNER_JOURNAL, INITIAL_JOURNAL)):
        return True
    from bakata_prod_release_executor import PackageGuardError, require_package_clear
    try:
        require_package_clear()
    except PackageGuardError:
        return True
    return False


def main():
    require(fcntl is not None and os.geteuid() == 0
            and Path("/proc/sys/kernel/hostname").read_text().strip() == HOST,
            "wrong-host")
    base = {"schema": SCHEMA, "host": HOST, "synthetic": False,
             "runner_invoked": False, "error_code": None, "effects_uncertain": False}
    return run_locked(base)


def run_locked(base):
    descriptor = os.open(LOCK, os.O_RDWR | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "r+b") as lock:
        info = os.fstat(lock.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0
                and stat.S_IMODE(info.st_mode) == 0o600, "unsafe-lock")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            # A contender observes; it must not overwrite the holder's status.
            receipt({**base, "decision": "skipped-lock-busy"})
            return 0
        if outcome_unreconciled():
            publish({**base, "decision": "reconciliation-required",
                     "error_code": "previous-outcome-unreconciled", "effects_uncertain": True})
            return 2
        if stop_requested():
            publish({**base, "decision": "stopped"})
            return 0
        if release_fenced():
            publish({**base, "decision": "policy-hold", "error_code": "release-fenced",
                     "unknown_hooks": 0, "review_required_hooks": 0})
            return 0
        # Inventory and dispatch share the same operations lock.
        found = inventory()
        decision, unknown, review = decide(found)
        base.update(pending=sum(found["pending"].values()), failed=sum(found["failed"].values()),
                    past_due=found["past_due"], in_progress=found["in_progress"],
                    decision=decision, unknown_hooks=unknown, review_required_hooks=review)
        if found["in_progress"] != 0:
            publish({**base, "decision": "policy-hold",
                     "error_code": "existing-action-in-progress"})
            return 0
        if decision != "maintenance":
            publish(base)
            return 0
        if stop_requested():
            publish({**base, "decision": "stopped"})
            return 0
        if release_fenced():
            publish({**base, "decision": "policy-hold", "error_code": "release-fenced"})
            return 0
        return invoke(base)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        try:
            publish_unless_locked({"schema": SCHEMA, "host": HOST, "synthetic": False,
                                   "decision": "error", "error_code": "runner-unavailable",
                                   "runner_invoked": False})
        except Exception:
            pass
        sys.exit(2)
