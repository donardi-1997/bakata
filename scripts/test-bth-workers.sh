#!/usr/bin/env bash
set -Eeuo pipefail
source scripts/bth-workers.sh
set -m
work=$(mktemp -d)
trap 'worker_abort; rm -rf "$work"' EXIT
BTH_MODE=parallel
a() { touch "$work/a"; for i in {1..100}; do [[ -e "$work/b" ]] && return 0; sleep .02; done; return 1; }
b() { touch "$work/b"; for i in {1..100}; do [[ -e "$work/a" ]] && return 0; sleep .02; done; return 1; }
pair a b
[[ -f "$work/a" && -f "$work/b" && ${#active_workers[@]} -eq 0 ]]
BTH_MODE=sequential
first() { touch "$work/first"; }
second() { [[ -e "$work/first" ]]; }
pair first second
bad() { return 17; }
good() { touch "$work/good"; }
worker_start bad
worker_start good
if worker_join; then echo 'worker error ignored' >&2; exit 1; fi
[[ -e "$work/good" && ${#active_workers[@]} -eq 0 ]]
echo 'BTH worker regression: OK'
