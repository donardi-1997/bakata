#!/bin/sh
set -eu
[ "$#" -eq 2 ]
sha=$1
cid=$2
printf '%s' "$sha" | grep -Eqx '[0-9a-f]{40}'
printf '%s' "$cid" | grep -Eqx '[0-9a-f]{64}'
status=0
# This wrapper is the SSH path: the receipt publisher must not pretend an
# SSM command exists.
export BAKATA_DEPLOY_TRANSPORT=ssh
/usr/bin/python3 /usr/local/lib/bakata/release_executor.py --sha "$sha" --correlation-id "$cid" || status=$?
# Publish evidence after the transaction; never change its exit status.
# Evidence goes to stderr: stdout is reserved for the executor receipt JSON.
receipt_python=/usr/bin/python3
if [ -x /opt/bakata/receipt-publisher/venv/bin/python3 ]; then
  receipt_python=/opt/bakata/receipt-publisher/venv/bin/python3
fi
"$receipt_python" /usr/local/lib/bakata/scripts/publish_release_receipt.py \
  --ssh-sha "$sha" --ssh-cid "$cid" 1>&2 || echo "receipt-unavailable" >&2
exit "$status"
