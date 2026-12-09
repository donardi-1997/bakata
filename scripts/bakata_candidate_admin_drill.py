#!/usr/bin/env python3
"""Private authenticated admin read with a disposable synthetic user.

Never uses a restored operator account, exports a cookie, or opens a port.
The temporary user is removed even when the HTTP probe fails.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

import bakata_candidate_wp_drill as wp

USERNAME = "bakata_isolated_admin_probe_20261208"
EMAIL = "bakata-isolated-admin-probe@example.invalid"
SECRET = wp.STATE / "admin-probe.env"
RECEIPT = wp.STATE / "admin-probe-receipt.json"

CREATE = (
    "$u=get_user_by('login','" + USERNAME + "');"
    "if($u){exit(2);} $id=wp_insert_user(['user_login'=>'" + USERNAME
    + "','user_email'=>'" + EMAIL + "','user_pass'=>getenv('ADMIN_PROBE_PASSWORD'),"
    "'role'=>'administrator','display_name'=>'Isolated probe']);"
    "if(is_wp_error($id)||!$id){exit(3);} echo 'created';"
)
REMOVE = (
    "require_once ABSPATH.'wp-admin/includes/user.php';"
    "$u=get_user_by('login','" + USERNAME + "');"
    "if(!$u||$u->user_email!=='" + EMAIL + "'){exit(2);}"
    "if(!wp_delete_user($u->ID)){exit(3);} echo 'removed';"
)
PROBE = r'''
error_reporting(0);
$host='bakata.store';
$base='http://bakata-recovery-wp-v3-20261208';
function request_local($path,$method='GET',$body='',$cookie=''){
  global $base,$host;
  // WordPress siteurl is HTTPS; the real reverse proxy supplies this header.
  // This HTTP-only Docker probe is not a test of Nginx or TLS termination.
  $headers="Host: $host\r\nX-Forwarded-Proto: https\r\n";
  if($cookie!=='')$headers.="Cookie: $cookie\r\n";
  if($method==='POST')$headers.="Content-Type: application/x-www-form-urlencoded\r\n";
  $context=stream_context_create(['http'=>['method'=>$method,'content'=>$body,
    'header'=>$headers,'timeout'=>10,'follow_location'=>0,'ignore_errors'=>true]]);
  $data=@file_get_contents($base.$path,false,$context);
  $lines=$http_response_header??[];
  $status=count($lines)?(int)(explode(' ',$lines[0])[1]??0):0;
  $cookies=[];
  foreach($lines as $line)if(stripos($line,'Set-Cookie: ')===0)
    $cookies[]=explode(';',substr($line,12),2)[0];
  return [$status,$cookies,$data===false?0:strlen($data)];
}
[$login,$pre]=request_local('/wp-login.php');
$pre=implode('; ',$pre);
$body=http_build_query(['log'=>'bakata_isolated_admin_probe_20261208',
  'pwd'=>getenv('ADMIN_PROBE_PASSWORD'),'wp-submit'=>'Log In',
  'testcookie'=>'1','redirect_to'=>'http://bakata.store/wp-admin/']);
[$post,$auth]=request_local('/wp-login.php','POST',$body,$pre);
$auth=array_merge($pre===''?[]:explode('; ',$pre),$auth);
$cookie=implode('; ',$auth);
[$admin,, $length]=request_local('/wp-admin/','GET','',$cookie);
$hasAuth=false;foreach($auth as $c)if(strpos($c,'wordpress_logged_in_')===0)$hasAuth=true;
echo json_encode(['login_page_status'=>$login,'login_post_status'=>$post,
  'admin_status'=>$admin,'admin_nonempty'=>$length>0,'auth_cookie_issued'=>$hasAuth]);
'''


def cli(code):
    command = ["docker", "run", "--rm", "--network", wp.NETWORK, "--no-healthcheck",
               "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
               "--env-file", str(wp.STATE / "wp-functional.env"),
               "--env-file", str(SECRET), "--volumes-from", wp.WP,
               "--entrypoint", "wp", wp.CLI_IMAGE, "--path=/var/www/html",
               "--skip-plugins", "--skip-themes", "eval", code]
    p = subprocess.run(command, capture_output=True, timeout=120)
    if p.returncode:
        raise RuntimeError("isolated-user-operation-failed")
    return p.stdout.decode().strip()


def probe():
    command = ["docker", "run", "--rm", "--network", wp.NETWORK, "--read-only",
               "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
               "--env-file", str(SECRET), "--entrypoint", "php", wp.WP_IMAGE,
               "-r", PROBE]
    p = subprocess.run(command, capture_output=True, timeout=90)
    if p.returncode:
        raise RuntimeError("private-admin-http-probe-failed")
    return json.loads(p.stdout)


def main():
    result = {"schema": "bakata-candidate-admin-probe-v1", "candidate": "bakata-prod-2gb",
              "production_activated": False, "public_ports": False}
    created = False
    try:
        if (os.geteuid() or Path("/proc/sys/kernel/hostname").read_text().strip()
                != "ip-172-26-0-229"):
            raise ValueError("wrong-candidate")
        if any(p.exists() or p.is_symlink() for p in (SECRET, RECEIPT)):
            raise ValueError("probe-file-already-exists")
        info = json.loads(subprocess.run(["docker", "inspect", wp.WP],
                                         capture_output=True, check=True).stdout)[0]
        net = json.loads(subprocess.run(["docker", "network", "inspect", wp.NETWORK],
                                        capture_output=True, check=True).stdout)[0]
        if (not info["State"]["Running"] or not net["Internal"]
                or info["HostConfig"]["NetworkMode"] != wp.NETWORK
                or info["HostConfig"]["PortBindings"] != {}
                or info["Config"]["Labels"].get("bakata.purpose") != "isolated-wp-recovery"):
            raise ValueError("unsafe-runtime")
        if wp.check_mounts() != 2:
            raise ValueError("mount-drift")
        fd = os.open(SECRET, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write("ADMIN_PROBE_PASSWORD=" + secrets.token_urlsafe(48) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        if cli(CREATE) != "created":
            raise RuntimeError("user-create-not-confirmed")
        created = True
        result["http"] = probe()
        h = result["http"]
        result["authenticated_admin_read"] = (h["login_page_status"] == 200
            and h["login_post_status"] in (302, 303)
            and h["admin_status"] == 200 and h["admin_nonempty"]
            and h["auth_cookie_issued"])
    except Exception as exc:
        result["error_class"] = type(exc).__name__
    finally:
        if created:
            try:
                result["synthetic_user_removed"] = cli(REMOVE) == "removed"
            except Exception as exc:
                result["synthetic_user_removed"] = False
                result["cleanup_error_class"] = type(exc).__name__
        SECRET.unlink(missing_ok=True)
        result["credential_file_removed"] = not SECRET.exists()
        result["status"] = ("passed" if result.get("authenticated_admin_read")
                            and result.get("synthetic_user_removed")
                            and result["credential_file_removed"] else "blocked")
        if result["status"] == "passed":
            fd = os.open(RECEIPT, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as stream:
                stream.write(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            result["receipt_sha256"] = hashlib.sha256(RECEIPT.read_bytes()).hexdigest()
        print(json.dumps(result, sort_keys=True), flush=True)
    return 0 if result["status"] == "passed" else 2


if __name__ == "__main__":
    sys.exit(main())
