#!/bin/sh
set -eu
[ "$#" -eq 2 ]
sha=$1
cid=$2
printf '%s' "$sha" | grep -Eqx '[0-9a-f]{40}'
printf '%s' "$cid" | grep -Eqx '[0-9a-f]{64}'
exec /usr/bin/python3 /usr/local/lib/bakata/release_executor.py --sha "$sha" --correlation-id "$cid"
