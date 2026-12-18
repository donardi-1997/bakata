#!/usr/bin/env bash
# CS-1B-3i - REVERSION: NO ejecutar salvo fallo; elimina la PKI del host.
# Ejecutar en el host PROD (misma sesion ssh -t -a que host-session.sh) solo si el procedimiento fallo a medias.
HDIR="/home/ubuntu/.cs-1b-3i-<STAMP>"   # sustituir <STAMP> por el del intento fallido
set -euo pipefail
case "$HDIR" in *'<'*|*'>'*) echo 'STOP: HDIR sin sustituir'; exit 1;; esac

sudo -n bash -s <<'ROOT'
set -eu
LC_ALL=C
export LC_ALL
if systemctl is-active --quiet bakata-host-agent-sts-broker.socket; then echo 'STOP: socket del broker activo'; exit 1; fi
if systemctl is-active --quiet bakata-host-agent-sts-broker.service; then echo 'STOP: servicio del broker activo'; exit 1; fi
if systemctl is-enabled --quiet bakata-host-agent-sts-broker.socket; then echo 'STOP: socket del broker habilitado'; exit 1; fi
if systemctl is-enabled --quiet bakata-host-agent-sts-broker.service; then echo 'STOP: servicio del broker habilitado'; exit 1; fi
test ! -S /run/bakata-host-agent-sts-broker/sts.sock
test ! -e /etc/bakata/runtime-consumes-current
if pgrep -f 'host_agent_sts_broker\.py' > /dev/null; then echo 'STOP: proceso del broker vivo'; exit 1; fi
echo 'PASS: broker inactive, no socket, no activation marker, no process'
ROOT

sudo -n rm -rf -- /etc/bakata/host-agent-broker/pki
sudo -n test ! -e /etc/bakata/host-agent-broker/pki || { echo 'STOP: pki presente'; exit 1; }
echo 'PASS pki removed'

case "$HDIR" in /home/ubuntu/.cs-1b-3i-*) ;; *) echo 'STOP'; exit 1 ;; esac
rm -f -- "$HDIR/broker-client.key.pem"
rm -rf -- "$HDIR"
test ! -e "$HDIR" || { echo 'STOP: temporal del host presente'; exit 1; }
echo 'PASS host temp removed'
