"""Fixed live C1 evidence collector for a quiescent, canonical runtime.

Not an entrypoint or an approval generator. The PHP bootstrap can execute
plugin hooks; it is NOT guaranteed read-only. A root-private, separately
reviewed probe policy must bind the actual config, release and probe before
bootstrap. No queue invocation; DB count is independently obtained via a
read-only transaction. Never bootstrap a stopped or transitional runtime.
Caller holds the shared operations lock; this function never opens the fence.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

import bakata_c1_application_evidence as app
import bakata_c1_host_containment as host
import bakata_c1_swap_journal as j
import bakata_prod_boot as boot
import bakata_prod_upstream as up
from bakata_c1_access_fence import AccessFence

POLICY = Path("/etc/bakata-commerce/application-live-probe.json")
SCHEMA = "bakata-c1-live-probe-policy-v1"
DOCKER = "/usr/bin/docker"
CONFIG = "/var/www/html/wp-config.php"
GUARD = "/var/www/html/" + app.GUARD
TOKEN = re.compile(r"[A-Za-z0-9_]{1,64}")
PREFIX = re.compile(r"[A-Za-z0-9_]{1,32}")

# Fixed source only: no caller-provided PHP, SQL, endpoints or secrets.
# The pre-bootstrap filters limit ordinary WP HTTP/mail paths. They are not
# a sandbox for arbitrary PHP, which remains subject to independent review.
PROBE = r"""
if (PHP_SAPI !== 'cli') exit(2);
ob_start();
require_once '/var/www/html/wp-includes/plugin.php';
add_filter('pre_http_request', static fn() => new WP_Error('c1_probe_http_blocked','Blocked'), PHP_INT_MAX, 3);
add_filter('pre_wp_mail', static fn() => true, PHP_INT_MAX, 2);
require '/var/www/html/wp-load.php';
$guard = \Bakata\Core\Observability\C1SchedulerContainment::class;
if (!class_exists($guard,false) || !class_exists('ActionScheduler_Store',false)
    || !did_action('action_scheduler_init') || !class_exists('WooCommerce',false)) exit(2);
$ref = new ReflectionClass($guard);
if ($ref->getFileName() !== '/var/www/html/wp-content/plugins/bakata-core/src/Observability/C1SchedulerContainment.php') exit(2);
global $wpdb;
$result = ['flags'=>$guard::evidence(), 'guard_sha256'=>hash_file('sha256',$ref->getFileName()),
    'config_sha256'=>hash_file('sha256','/var/www/html/wp-config.php'),
    'database'=>DB_NAME, 'prefix'=>$wpdb->prefix];
if (ob_get_clean() !== '') exit(2);
echo json_encode($result,JSON_THROW_ON_ERROR);
"""
PROBE_SHA256 = hashlib.sha256(PROBE.encode()).hexdigest()


def command(*args, input=None, timeout=20):
    result = subprocess.run([DOCKER, *args], input=input, capture_output=True, timeout=timeout,
                            env={"PATH":"/usr/bin:/bin","LANG":"C"})
    j.require(result.returncode == 0 and 0 < len(result.stdout) <= 2*1024*1024,
              "c1-live-collector-command-failed")
    return result.stdout


def parse(raw):
    return json.loads(raw, object_pairs_hook=j.unique)


def probe_policy(policy, releases):
    j.require(type(policy) is dict and set(policy)=={
        "schema","host","review","releases","probe_sha256","config_sha256","database","prefix"
    } and policy["schema"]==SCHEMA and policy["host"]==up.HOST
        and isinstance(policy["review"],str) and bool(policy["review"].strip())
        and type(policy["releases"]) is list and all(isinstance(v,str) for v in policy["releases"])
        and policy["releases"]==sorted(set(releases))
        and policy["probe_sha256"]==PROBE_SHA256 and j.is_id(policy["config_sha256"])
        and isinstance(policy["database"],str) and TOKEN.fullmatch(policy["database"])
        and isinstance(policy["prefix"],str) and PREFIX.fullmatch(policy["prefix"]),
        "c1-live-probe-review-invalid")
    return policy


def snapshot(identity, database_id, release):
    # Filtered inspect avoids fetching Config.Env/credentials into Python.
    current = up.resolve_release()
    j.require(current == up.RELEASES / release, "c1-live-pointer-drift")
    net = parse(command("network","inspect",up.NETWORK))
    j.require(type(net) is list and len(net)==1,"c1-live-network-invalid")
    rows = [parse(command("inspect","--type=container","--format",boot.FORMAT,name))
            for name in (up.WP,up.DB)]
    wp, db = rows
    j.require(wp["id"]==identity and db["id"]==database_id,"c1-live-identity-drift")
    commerce = up.commerce_context()
    j.require(boot.validate_pinned(net[0],wp,db,current,commerce=commerce)==(True,True),
              "c1-live-runtime-not-running")
    up.resolve(net[0],wp,db,current,commerce=commerce)
    # Bind process generation as well as identity (restart invalidates observation).
    starts = []
    for ident in (identity,database_id):
        raw = command("inspect","--type=container","--format","{{.State.StartedAt}}",ident)
        value=raw.decode("ascii").strip()
        j.require(bool(value) and len(value)<=64,"c1-live-start-time-invalid")
        starts.append(value)
    return (current.name,net[0]["Id"],wp,db,commerce,tuple(starts))


def file_hashes(identity):
    raw=command("exec","--user","33:33",identity,"/usr/bin/sha256sum",CONFIG,GUARD)
    expected=(CONFIG,GUARD)
    rows=raw.decode("ascii").splitlines()
    j.require(len(rows)==2,"c1-live-file-hash-invalid")
    result={}
    for row,name in zip(rows,expected):
        m=re.fullmatch(r"([0-9a-f]{64})  (.+)",row)
        j.require(m is not None and m[2]==name,"c1-live-file-hash-invalid")
        result[name]=m[1]
    return result


def active_actions(database_id, policy):
    j.require(j.is_id(database_id) and isinstance(policy.get("database"),str)
              and TOKEN.fullmatch(policy["database"]) and isinstance(policy.get("prefix"),str)
              and PREFIX.fullmatch(policy["prefix"]),"c1-live-count-binding-invalid")
    # Schema/table identifiers have been validated; shell expands only the
    # existing DB password inside the exact DB container, never in output.
    sql=("SET SESSION TRANSACTION READ ONLY;START TRANSACTION;"
         "SELECT COUNT(*) FROM `"+policy["prefix"]+"actionscheduler_actions` "
         "WHERE status='in-progress';ROLLBACK;")
    raw=command("exec","-i",database_id,"/bin/sh","-ec",
                'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb --protocol=socket -uroot '
                '--batch --skip-column-names --database="$1"',
                "c1-live-count",policy["database"],input=sql.encode(),timeout=15)
    value=raw.decode("ascii").strip()
    j.require(re.fullmatch(r"[0-9]{1,18}",value) is not None,"c1-live-count-invalid")
    return int(value)


def collect(*, transaction, identity, database_id, release, releases):
    """Return a verified observation; never a deployment/activation decision."""
    j.require(os.geteuid()==0 and Path("/proc/sys/kernel/hostname").read_text().strip()==up.HOST,
              "wrong-host")
    j.require(type(releases) in (tuple,list) and 1<=len(releases)<=2
              and all(isinstance(n,str) and up.RELEASE_NAME.fullmatch(n) for n in releases)
              and len(set(releases))==len(releases)
              and all(j.is_id(v) for v in (transaction,identity,database_id))
              and len({transaction,identity,database_id})==3
              and isinstance(release,str) and up.RELEASE_NAME.fullmatch(release)
              and release in releases,"c1-live-input-invalid")
    names=tuple(releases)
    policy=app.verify_release_set(names)
    reviewed=probe_policy(parse(host.read_private(POLICY,private=True)),names)
    fence=AccessFence(j.Journal())
    host.verify_host()
    fence.verify_closed(transaction)
    before=snapshot(identity,database_id,release)
    hashes=file_hashes(identity)
    j.require(hashes=={CONFIG:reviewed["config_sha256"],
                      GUARD:policy["releases"][release]["guard_sha256"]},
              "c1-live-reviewed-files-drift")
    j.require(active_actions(database_id,reviewed)==0,"c1-live-active-actions")
    # Capture time BEFORE bootstrap so slow observations never look fresh.
    captured=dt.datetime.now(dt.timezone.utc)
    raw=command("exec","--user","33:33",identity,"/usr/bin/timeout","--signal=TERM",
                "--kill-after=3s","20s","php","-r",PROBE,timeout=30)
    j.require(len(raw)<=4096,"c1-live-probe-output-invalid")
    result=parse(raw)
    j.require(type(result) is dict and set(result)=={
        "flags","guard_sha256","config_sha256","database","prefix"}
        and result["guard_sha256"]==hashes[GUARD]
        and result["config_sha256"]==hashes[CONFIG]
        and result["database"]==reviewed["database"] and result["prefix"]==reviewed["prefix"],
        "c1-live-probe-binding-drift")
    count=active_actions(database_id,reviewed)
    j.require(snapshot(identity,database_id,release)==before
              and file_hashes(identity)==hashes,"c1-live-runtime-drift")
    host.verify_host()
    fence.verify_closed(transaction)
    evidence=dict(schema=app.LIVE_SCHEMA,host=up.HOST,transaction=transaction,
                  wordpress_id=identity,release=release,guard_sha256=hashes[GUARD],
                  captured_at=captured.isoformat(),runtime_running=True,
                  flags=result["flags"],in_progress=count)
    app.verify_live_evidence(evidence,policy=policy,transaction=transaction,
                             identity=identity,release=release,now=dt.datetime.now(dt.timezone.utc))
    return evidence
