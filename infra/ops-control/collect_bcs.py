"""Read-only BCS projection transport for Control.

Runs exactly one fixed SSM read on the production node and validates the
result with the BCS reference reader (via bcs_projection). The read uses the
WordPress container's PHP binary, not wp-cli, which is not guaranteed to be
installed in production, and discovers the container by the composite
runtime's release label (exactly one match), never by a historical purpose
label. No caller input reaches the shell command; the projection is never
written back and no database is queried directly.
"""
import json
import time

import action_scheduler
import bcs_projection

# Must match scripts/bakata_ops_targets.py ("production"); a test enforces it.
NODE = "mi-00a0a0f9c8820db5c"
REGION = "us-east-1"
MAX_OUTPUT = 65536
SCHEDULER_STATUS_PATH = "/var/lib/bakata/production/scheduler-status.json"
# Private persistent storage outside the WordPress document root; written by BCS.
EXPORT_PATH = "/var/lib/bakata-bcs/control-projection.json"
EXPORT_COMMAND = r'''set -eu
file=/var/lib/bakata-bcs/control-projection.json
test -f "$file"
test ! -L "$file"
owner=$(stat -c %u "$file")
test "$owner" = 33 -o "$owner" = 0
mode=$(stat -c %a "$file")
test "$mode" = 640 -o "$mode" = 600
test "$(stat -c %s "$file")" -le 65536
exec head -c 65537 "$file"
'''
# The composite runtime identifies its WordPress consumer with the release label,
# not the historical purpose label. Exactly one match is required.
HOST_COMMAND = r'''set -eu
wp=
for container in $(docker ps -q --filter label=bakata.release); do
  if docker inspect --format '{{range .Mounts}}{{.Destination}} {{end}}' "$container" | grep -qw /var/www/html; then
    test -z "$wp" || exit 3
    wp=$container
  fi
done
test -n "$wp"
exec docker exec "$wp" php /var/www/html/wp-content/plugins/bakata-core/bin/bcs-control-projection.php
'''


# Fixed read of the Action Scheduler aggregate. The status file is optional:
# without it the helper still reports database counts and unknown runner state.
SCHEDULER_COMMAND = r'''set -eu
wp=
for container in $(docker ps -q --filter label=bakata.release); do
  if docker inspect --format '{{range .Mounts}}{{.Destination}} {{end}}' "$container" | grep -qw /var/www/html; then
    test -z "$wp" || exit 3
    wp=$container
  fi
done
test -n "$wp"
if test -r /var/lib/bakata/production/scheduler-status.json; then
  exec docker exec -i "$wp" php /var/www/html/wp-content/plugins/bakata-core/bin/action-scheduler-observability.php < /var/lib/bakata/production/scheduler-status.json
fi
exec docker exec -i "$wp" php /var/www/html/wp-content/plugins/bakata-core/bin/action-scheduler-observability.php < /dev/null
'''


def _node(value):
    if (not isinstance(value, str) or not value.startswith("mi-") or len(value) != 20
            or not all(ch in "0123456789abcdef" for ch in value[3:])):
        raise ValueError("invalid-node")
    return value


def read_projection(invocation, schema, node=NODE, now=None):
    """``invocation(node, command, timeout)`` returns (status, stdout, code).

    The caller supplies the transport so the read-only contract is testable
    without AWS; the command itself is fixed.
    """
    _node(node)
    if not callable(invocation):
        raise ValueError("invalid-transport")
    status, stdout, code = invocation(node, HOST_COMMAND, 60)
    if status != "Success" or code != 0:
        raise ValueError("host-read-failed")
    if not isinstance(stdout, str) or not 0 < len(stdout.encode("utf-8")) <= MAX_OUTPUT:
        raise ValueError("host-output-invalid")
    result = bcs_projection.projection(stdout, schema, now=now)
    result["transport"] = {"document": "AWS-RunShellScript", "node": node,
                           "read_only": True, "option": "bakata_bcs_control_projection"}
    return result


def ssm_invocation(profile, node=NODE, region=REGION):
    """Fixed AWS CLI transport; never prints command output or credentials."""
    import subprocess

    def invoke(target, command, timeout):
        _node(target)
        parameters = json.dumps({"commands": [command], "executionTimeout": [str(timeout)]})
        command_id = subprocess.run(
            ["aws", "--profile", profile, "--region", region, "ssm", "send-command",
             "--instance-ids", target, "--document-name", "AWS-RunShellScript",
             "--parameters", parameters, "--timeout-seconds", str(timeout),
             "--comment", "Control read-only BCS projection",
             "--query", "Command.CommandId", "--output", "text"],
            capture_output=True, text=True, check=True, timeout=60).stdout.strip()
        if not command_id:
            raise ValueError("invocation-failed")
        for _ in range(25):
            result = subprocess.run(
                ["aws", "--profile", profile, "--region", region, "ssm", "get-command-invocation",
                 "--command-id", command_id, "--instance-id", target, "--output", "json"],
                capture_output=True, text=True)
            if result.returncode:
                time.sleep(3)
                continue
            row = json.loads(result.stdout)
            if row.get("Status") not in ("Pending", "InProgress", "Delayed"):
                return row.get("Status"), row.get("StandardOutputContent", ""), row.get("ResponseCode")
            time.sleep(3)
        raise ValueError("invocation-timeout")

    return invoke

def read_export(invocation, schema, node=NODE, now=None):
    """Read the BCS atomic export from private storage outside the web root."""
    _node(node)
    if not callable(invocation):
        raise ValueError("invalid-transport")
    status, stdout, code = invocation(node, EXPORT_COMMAND, 60)
    if status != "Success" or code != 0:
        raise ValueError("host-read-failed")
    if not isinstance(stdout, str) or not 0 < len(stdout.encode("utf-8")) <= MAX_OUTPUT:
        raise ValueError("host-output-invalid")
    result = bcs_projection.projection(stdout, schema, now=now)
    result["transport"] = {"document": "AWS-RunShellScript", "node": node, "read_only": True,
                           "source": "private-file-export", "path": EXPORT_PATH}
    return result


def read_scheduler(invocation, node=NODE, now=None):
    """Read the fixed Action Scheduler aggregate over SSM. Never enables or runs it."""
    _node(node)
    if not callable(invocation):
        raise ValueError("invalid-transport")
    status, stdout, code = invocation(node, SCHEDULER_COMMAND, 60)
    if status != "Success" or code != 0:
        raise ValueError("host-read-failed")
    if not isinstance(stdout, str) or not 0 < len(stdout.encode("utf-8")) <= MAX_OUTPUT:
        raise ValueError("host-output-invalid")
    try:
        document = json.loads(stdout)
    except ValueError:
        raise ValueError("host-output-invalid")
    view = action_scheduler.aggregate(document, now=now)
    if view["state"] == "unknown":
        raise ValueError("scheduler-aggregate-invalid")
    return {"view": view, "document": document, "read_only": True,
            "transport": {"document": "AWS-RunShellScript", "node": node,
                          "source": "bakata-action-scheduler-v1",
                          "status_file": SCHEDULER_STATUS_PATH}}
