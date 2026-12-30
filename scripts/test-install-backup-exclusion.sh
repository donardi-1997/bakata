#!/usr/bin/env bash
# Rehearses infra/prod4gb/install-backup-exclusion.sh on a temporary copy of the
# installed script; docker is simulated, files and tar rules are real.
# Usage: scripts/test-install-backup-exclusion.sh   (needs flock for the lock case)
set -uo pipefail
cd "$(dirname "$0")/.."
state=$(mktemp -d); trap 'rm -rf "$state"' EXIT
git show "${BASE_REF:-e5ecc39b}:infra/prod4gb/bakata-prod-backup" > "$state/old"
export BAKATA_BACKUP_SCRIPT=$state/bakata-prod-backup
target=$BAKATA_BACKUP_SCRIPT
reset(){ rm -f "$target" "$target.pre-media" "$target.tmp"; command cp "$state/old" "$target"; chmod 755 "$target"; : > "$state/docker"; }
docker(){ echo "$*" >> "$state/docker"; [ "${FAIL_TAR:-0}" != 1 ]; }
sudo(){ "$@"; }
cp(){ if [ "${FAIL_COPY:-0}" = 1 ]; then return 47; fi; command cp "$@"; }
mv(){
  command mv "$@" || return
  # Once, right after the new script is in place: a dropped session or a bad write.
  if [ -n "${INTERRUPT:-}" ] && ! cmp -s "$target" "$state/old"; then kill -"$INTERRUPT" "$BASHPID"; fi
  if [ "${CORRUPT:-0}" = 1 ] && ! cmp -s "$target" "$state/old"; then echo '# broken' >> "$target"; fi
}
command -v flock >/dev/null || { flock(){ :; }; simulated=1; }
source infra/prod4gb/install-backup-exclusion.sh
fail(){ echo "FAIL: $1"; exit 1; }
has(){ grep -qF -- "$2" <<<"$1" || fail "expected '$2' in: $1"; }
unchanged(){ cmp -s "$target" "$state/old" || fail "$1: installed script changed"; }
mode(){ stat -c %a "$target"; }

reset; has "$(backupexclude check)" "listo para aplicar"; unchanged check; [ ! -e "$target.pre-media" ] || fail 'check wrote a copy'; echo "ok check"
before_mode=$(mode)
out=$(backupexclude apply) || fail "apply: $out"; has "$out" "ya no copia"
cmp -s "$target" infra/prod4gb/bakata-prod-backup || fail 'installed script differs from the repository'
cmp -s "$target.pre-media" "$state/old" || fail 'previous copy differs'
[ "$(mode)" = "$before_mode" ] && [ ! -e "$target.tmp" ] || fail 'mode or temporary file'
has "$(cat "$state/docker")" "exec bakata-cutover-wp tar"; echo "ok apply"
has "$(backupexclude check)" "YA excluye"; has "$(backupexclude apply)" "ya excluia"
cmp -s "$target.pre-media" "$state/old" || fail 'repeat overwrote the previous copy'; echo "ok repeat"
has "$(backupexclude rollback)" "restaurado"; unchanged rollback; [ "$(mode)" = "$before_mode" ] || fail 'rollback mode'
has "$(backupexclude rollback)" "ya esta instalado"; echo "ok rollback"

for failure in FAIL_TAR FAIL_COPY; do
  reset; export "$failure=1"
  out=$(backupexclude apply 2>/dev/null) && fail "$failure accepted: $out"
  unset "$failure"; has "$out" "No se cambio nada"; unchanged "$failure"
done
echo "ok failed probe or failed copy change nothing"
reset; out=$(CORRUPT=1 backupexclude apply) && fail "bad write accepted"; has "$out" "quedo el script anterior"; unchanged "bad write"; echo "ok failed verification restores"
for signal in INT TERM HUP; do
  reset; out=$(INTERRUPT=$signal backupexclude apply) && fail "interrupted apply ($signal) succeeded"
  has "$out" "quedo el script anterior"; unchanged "$signal"
done
echo "ok interruption restores"
reset; echo '# local change' >> "$target"; sum=$(sha256sum < "$target")
for action in check apply rollback; do has "$(backupexclude $action)" "No se cambio nada"; done
[ "$(sha256sum < "$target")" = "$sum" ] && [ ! -e "$target.pre-media" ] || fail 'unexpected script touched'; echo "ok unexpected script is refused"
reset; backupexclude apply >/dev/null; rm "$target.pre-media"; has "$(backupexclude rollback)" "no hay copia"
rm "$target"; has "$(backupexclude apply)" "no encuentro"; [ ! -e "$target" ] || fail 'created a script'
reset; has "$(backupexclude nope)" "usa: backupexclude"; unchanged usage; echo "ok refusals"
reset
if [ -n "${simulated:-}" ]; then
  flock(){ return 1; }; has "$(backupexclude apply)" "ya hay otra ejecucion"; echo "ok second run refused (lock simulated)"
else
  exec 8>/tmp/backupexclude.lock; flock -n 8 || fail 'cannot take the lock'
  has "$(backupexclude apply 8>&-)" "ya hay otra ejecucion"; exec 8>&-; echo "ok second run refused (real lock)"
fi
unchanged "locked run"
echo ALL-OK
