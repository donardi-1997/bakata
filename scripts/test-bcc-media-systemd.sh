#!/usr/bin/env bash
# Run in a disposable Linux/WSL environment with a real systemd user manager.
# Uses transient user units and shell fixtures only: no Docker or installed units are changed.
set -euo pipefail
[[ $(ps -p 1 -o comm=) == systemd ]] || { echo 'systemd is not PID 1' >&2; exit 2; }
systemctl --user show -p Version --value >/dev/null
src=$(cd "$(dirname "$0")/../infra/prod4gb" && pwd)
d=$(mktemp -d)
m="wa12-media-${d##*.}"; t="wa12-text-${d##*.}"
cleanup() {
    local status=$?
    if ((status)); then
        systemctl --user show -p ActiveState -p Result "$m.service" "$t.service" >&2 || true
    fi
    systemctl --user stop "$m.timer" "$m.service" "$t.service" 2>/dev/null || true
    rm -rf -- "$d"
}
trap cleanup EXIT
install -m 0644 "$src/bakata-bcc-media.service" "$src/bakata-bcc-media.timer" "$d/"
systemd-analyze verify --man=no "$d/bakata-bcc-media.service" "$d/bakata-bcc-media.timer"
systemd-run --user --unit="$m" --property=Type=oneshot --on-active=1s --timer-property=AccuracySec=1ms \
    /usr/bin/flock -n -E 75 "$d/media.lock" /usr/bin/bash -c '
        set -e
        : > "$1/ready"
        timeout 15 bash -c '\''until [[ -e "$1/text" ]]; do sleep .05; done'\'' bash "$1"
        : > "$1/media-done"
    ' bash "$d"
await_file() { timeout 12 bash -c 'until [[ -e "$1" ]]; do sleep .05; done' bash "$1"; }
await_file "$d/ready"
[[ $(systemctl --user show -p ActiveState --value "$m.service") == activating ]]
[[ -n $(systemctl --user show -p InvocationID --value "$m.service") ]]
rc=0; flock -n -E 75 "$d/media.lock" true || rc=$?
[[ $rc == 75 ]]
systemd-run --user --wait --unit="$t" --property=Type=oneshot /usr/bin/bash -c '
    test ! -e "$1/media-done" && printf "one\n" >> "$1/text"
' bash "$d"
await_file "$d/media-done"
[[ $(wc -l < "$d/text") == 1 ]]
echo 'PASS: timer launched media; text completed independently; media lock rejected a duplicate'
