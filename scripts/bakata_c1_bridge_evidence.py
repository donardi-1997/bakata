"""Transaction-bound evidence for the first guarded release only.

The ordinary native-guard collector and release admission remain unchanged.
This candidate is not wired into an installed executor. The caller holds
the shared operations lock. Static checks work on stopped transitions;
live checks require the canonical running identity and a closed fence.
No policy issuance, queue invocation, deployment or activation authority.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re

import bakata_c1_application_evidence as app
import bakata_c1_bridge_enrollment as bridge
import bakata_c1_host_containment as host
import bakata_c1_live_collector as live
import bakata_c1_swap_journal as j
import bakata_c1_writer_containment as writers
import bakata_prod_release_executor as outer
import bakata_prod_upstream as up
from bakata_c1_access_fence import AccessFence

POLICY = Path("/etc/bakata-commerce/first-release-bridge-probe.json")
SCHEMA = "bakata-c1-first-release-bridge-probe-v1"
LIVE_SCHEMA = "bakata-c1-first-release-bridge-live-v1"
MU = "/var/www/html/wp-content/mu-plugins"
LOADER = MU + "/" + bridge.LOADER
COMPANION = MU + "/" + bridge.GUARD
NATIVE = live.GUARD
# The exact probe is separately reviewed. As with the normal probe, PHP
# bootstrap may execute plugin hooks; these filters are not a PHP sandbox.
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
if (WPMU_PLUGIN_DIR !== '/var/www/html/wp-content/mu-plugins'
    || WP_PLUGIN_DIR !== '/var/www/html/wp-content/plugins') exit(2);
$mu = wp_get_mu_plugins();
$loader = WPMU_PLUGIN_DIR . '/000-bakata-c1-first-release.php';
$companion = WPMU_PLUGIN_DIR . '/bakata-c1-bridge/guard.php';
if (!$mu || $mu[0] !== $loader || !in_array($loader,get_included_files(),true)) exit(2);
$origin = (new ReflectionClass($guard))->getFileName();
if (!in_array($origin,[$companion,WP_PLUGIN_DIR.'/bakata-core/src/Observability/C1SchedulerContainment.php'],true)) exit(2);
global $wpdb;
$result = ['flags'=>$guard::evidence(),'origin'=>$origin,
    'guard_sha256'=>hash_file('sha256',$origin),
    'loader_sha256'=>hash_file('sha256',$loader),
    'companion_sha256'=>hash_file('sha256',$companion),
    'config_sha256'=>hash_file('sha256','/var/www/html/wp-config.php'),
    'database'=>DB_NAME,'prefix'=>$wpdb->prefix,'mu_plugins'=>$mu];
if (ob_get_clean() !== '') exit(2);
echo json_encode($result,JSON_THROW_ON_ERROR);
"""
PROBE_SHA256 = hashlib.sha256(PROBE.encode()).hexdigest()


def binding(record, prepared):
    j.validate(record)
    j.validate(prepared)
    j.require(prepared["phase"]=="prepared" and
              all(record[k]==v for k,v in prepared.items() if k not in ("phase","candidate_id")),
              "c1-bridge-evidence-descriptor-drift")


def validate_review(value, record, enrollment, pins):
    prepared=bridge.validate_policy(enrollment,enrollment["prepared"])["prepared"]
    binding(record,prepared)
    j.require(type(value) is dict and set(value)=={
        "schema","host","review","transaction","policies","probe_sha256","database","prefix"
    } and value["schema"]==SCHEMA and value["host"]==up.HOST
        and isinstance(value["review"],str) and bool(value["review"].strip())
        and value["transaction"]==prepared["transaction"] and value["policies"]==pins
        and set(pins)=={"enrollment","host","writers"} and all(j.is_id(v) for v in pins.values())
        and value["probe_sha256"]==PROBE_SHA256
        and isinstance(value["database"],str) and live.TOKEN.fullmatch(value["database"])
        and isinstance(value["prefix"],str) and live.PREFIX.fullmatch(value["prefix"]),
        "c1-bridge-probe-review-invalid")
    return value


def read_review(record):
    raw=host.read_private(bridge.POLICY,private=True)
    enrollment=json.loads(raw,object_pairs_hook=j.unique)
    pins={"enrollment":bridge.sha(raw),
          "host":bridge.sha(host.read_private(host.POLICY,private=True)),
          "writers":bridge.sha(host.read_private(writers.POLICY,private=True))}
    review=host.read_private(POLICY,private=True)
    value=validate_review(json.loads(review,object_pairs_hook=j.unique),record,enrollment,pins)
    return enrollment,value,bridge.sha(review)


def verify_release_pair(record):
    old=up.RELEASES/record["old_release"]
    new=up.RELEASES/record["new_release"]
    for path in (old,new):
        outer.verify_release(path)
    j.require(not os.path.lexists(old/app.GUARD) and
              bridge.sha(host.read_private(new/app.GUARD))==bridge.GUARD_SHA,
              "c1-bridge-evidence-release-drift")


def volume_binding(backend, record, data):
    for identity in data["slots"].values():
        if identity is None:
            continue
        info=backend.one("container",identity)
        mounts=[m for m in info["Mounts"] if m["Destination"]=="/var/www/html"]
        j.require(info["Id"]==identity and len(mounts)==1 and
                  mounts[0]["Type"]=="volume" and mounts[0]["Name"]==bridge.VOLUME
                  and mounts[0]["Source"]==str(bridge.ROOT) and mounts[0]["RW"] is True,
                  "c1-bridge-evidence-volume-drift")
    volume=backend.one("volume",bridge.VOLUME)
    j.require(volume["Name"]==bridge.VOLUME and volume["Driver"]=="local"
              and volume["Mountpoint"]==str(bridge.ROOT) and volume.get("Options") in ({},None),
              "c1-bridge-evidence-volume-drift")


def verify_static(record,backend):
    """Review both immutable releases and exact shared bridge custody."""
    j.require(os.geteuid()==0 and Path("/proc/sys/kernel/hostname").read_text().strip()==up.HOST,
              "c1-bridge-evidence-wrong-host")
    admitted=read_review(record)
    enrollment,_,_=admitted
    verify_release_pair(record)
    host.verify_host()
    data=backend.inventory(record)
    volume_binding(backend,record,data)
    writers.verify(record,backend)
    bridge.inspect_layout(bridge.ROOT,enrollment,installed=True)
    j.require(read_review(record)==admitted,"c1-bridge-evidence-policy-drift")
    return admitted


def selected_identity(record,data):
    release=data["pointer_release"]
    j.require(release in (record["old_release"],record["new_release"]),
              "c1-bridge-evidence-pointer-drift")
    identity=(record["old_policy"]["wordpress_id"] if release==record["old_release"]
              else record["candidate_id"])
    j.require(j.is_id(identity) and data["slots"]["canonical"]==identity
              and data["policy"]==dict(record["old_policy"],wordpress_id=identity)
              and data["database_id"]==record["database_id"],
              "c1-bridge-evidence-runtime-drift")
    return identity,release


def origin_for(record,release):
    j.require(release in (record["old_release"],record["new_release"]),
              "c1-bridge-evidence-release-drift")
    return COMPANION if release==record["old_release"] else NATIVE


def file_hashes(identity,origin):
    expected=(live.CONFIG,LOADER,COMPANION)+( (NATIVE,) if origin==NATIVE else () )
    raw=live.command("exec","--user","33:33",identity,"/usr/bin/sha256sum",*expected)
    rows=raw.decode("ascii").splitlines()
    j.require(len(rows)==len(expected),"c1-bridge-evidence-file-hash-invalid")
    result={}
    for row,name in zip(rows,expected):
        match=re.fullmatch(r"([0-9a-f]{64})  (.+)",row)
        j.require(match is not None and match[2]==name,"c1-bridge-evidence-file-hash-invalid")
        result[name]=match[1]
    return result


def expected_hashes(enrollment,origin):
    result={live.CONFIG:enrollment["config_sha256"],LOADER:bridge.LOADER_SHA,
            COMPANION:bridge.GUARD_SHA}
    if origin==NATIVE:
        result[NATIVE]=bridge.GUARD_SHA
    return result


def validate_observation(result,enrollment,review,origin):
    expected_mu=sorted(MU+"/"+name for name,row in bridge.expected_tree(enrollment).items()
                       if "/" not in name and name.endswith(".php") and row["type"]=="file")
    j.require(type(result) is dict and set(result)=={
        "flags","origin","guard_sha256","loader_sha256","companion_sha256",
        "config_sha256","database","prefix","mu_plugins"
    } and result["origin"]==origin and result["guard_sha256"]==bridge.GUARD_SHA
        and result["loader_sha256"]==bridge.LOADER_SHA and result["companion_sha256"]==bridge.GUARD_SHA
        and result["config_sha256"]==enrollment["config_sha256"]
        and result["database"]==review["database"] and result["prefix"]==review["prefix"]
        and result["mu_plugins"]==expected_mu,"c1-bridge-evidence-probe-binding-drift")
    flags=result["flags"]
    j.require(type(flags) is dict and set(flags)==app.FLAGS and all(v is True for v in flags.values()),
              "c1-bridge-evidence-guards-unverified")


def collect(record,backend):
    """Fixed probe, fresh live evidence only; no approval or fence changes."""
    j.validate(record)
    fence=AccessFence(j.Journal())
    tx=record["transaction"]
    fence.verify_closed(tx)
    admitted=verify_static(record,backend)
    enrollment,review,_=admitted
    identity,release=selected_identity(record,backend.inventory(record))
    origin=origin_for(record,release)
    db=record["database_id"]
    before=live.snapshot(identity,db,release)
    hashes=expected_hashes(enrollment,origin)
    j.require(file_hashes(identity,origin)==hashes,"c1-bridge-evidence-reviewed-files-drift")
    j.require(live.active_actions(db,review)==0,"c1-bridge-evidence-active-actions")
    captured=dt.datetime.now(dt.timezone.utc)
    raw=live.command("exec","--user","33:33",identity,"/usr/bin/timeout","--signal=TERM",
                     "--kill-after=3s","20s","php","-r",PROBE,timeout=30)
    j.require(len(raw)<=16384,"c1-bridge-evidence-probe-output-invalid")
    result=live.parse(raw)
    validate_observation(result,enrollment,review,origin)
    j.require(live.active_actions(db,review)==0,"c1-bridge-evidence-active-actions")
    j.require(verify_static(record,backend)==admitted
              and selected_identity(record,backend.inventory(record))==(identity,release)
              and live.snapshot(identity,db,release)==before
              and file_hashes(identity,origin)==hashes,"c1-bridge-evidence-runtime-drift")
    fence.verify_closed(tx)
    age=dt.datetime.now(dt.timezone.utc)-captured
    j.require(dt.timedelta(0)<=age<=app.MAX_AGE,"c1-bridge-evidence-stale")
    return dict(schema=LIVE_SCHEMA,host=up.HOST,transaction=tx,wordpress_id=identity,
                database_id=db,release=release,origin=origin,guard_sha256=bridge.GUARD_SHA,
                loader_sha256=bridge.LOADER_SHA,probe_sha256=PROBE_SHA256,
                captured_at=captured.isoformat(),flags=result["flags"],in_progress=0,
                runtime_running=True,deployment_authorized=False,activation_authorized=False)
