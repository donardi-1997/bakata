#!/usr/bin/env bash
# GA-10 host runner (sandbox only, root, over SSH). SSM is stopped, masked and its
# credential file moved aside for the whole rehearsal; an EXIT trap ALWAYS
# restores credentials, unmasks and restarts SSM, so a failure cannot leave the
# host without its management path. Production paths are never touched: the
# rehearsal runs in an isolated base under /var/lib/bakata/ga10.
# Usage: ga10_host_run.sh <dir-with-ga10_rehearsal.py-and-executor>
set -u
SRC="${1:?source dir}"
[ "$(id -u)" = 0 ] || { echo "refused: root required"; exit 2; }
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
ROOT=/var/lib/bakata/ga10
BIN="$ROOT/bin-$STAMP"
EVID="$ROOT/evidence-$STAMP"
BASE="$ROOT/base-$STAMP"
CRED=/root/.aws/credentials
HELD="$ROOT/credentials.held-$STAMP"
install -d -m 0700 "$ROOT" "$BIN" "$EVID"
install -m 0600 "$SRC/ga10_rehearsal.py" "$SRC/bakata_prod_release_executor.py" "$BIN/"
mark() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$1" >> "$EVID/marks.log"; }
state() { printf 'ssm active=%s enabled=%s cred_present=%s current=%s\n' \
  "$(systemctl is-active amazon-ssm-agent)" "$(systemctl is-enabled amazon-ssm-agent)" \
  "$([ -e "$CRED" ] && echo yes || echo no)" "$(readlink -e /srv/bakata/current)"; }
RESTORED=0
restore() {
  [ "$RESTORED" = 1 ] && return
  RESTORED=1
  [ -e "$HELD" ] && [ ! -e "$CRED" ] && mv "$HELD" "$CRED"
  systemctl unmask amazon-ssm-agent
  systemctl start amazon-ssm-agent
  sleep 3
  mark "T_RESTORE $(state)"
}
trap restore EXIT
sha256sum "$CRED" > "$EVID/credentials.sha256" 2>/dev/null
mark "S-1 baseline $(state)"
mark "T_MASK begin"
systemctl stop amazon-ssm-agent && systemctl mask amazon-ssm-agent
mv "$CRED" "$HELD"
mark "S-4 masked $(state)"
if [ "$(systemctl is-active amazon-ssm-agent)" = inactive ] \
   && [ "$(systemctl is-enabled amazon-ssm-agent)" = masked ] && [ ! -e "$CRED" ]; then
  mark "S-4 PASS inactive+masked+credentials-retired"
else
  mark "S-4 FAIL"; exit 3
fi
python3 "$BIN/ga10_rehearsal.py" --base "$BASE" --evidence "$EVID/rehearsal.json" > /dev/null
RC=$?
mark "S-6/S-7 rehearsal rc=$RC $(state)"
restore
sha256sum -c "$EVID/credentials.sha256" >> "$EVID/marks.log" 2>&1
mark "S-10 final $(state)"
echo "$EVID"
exit "$RC"
