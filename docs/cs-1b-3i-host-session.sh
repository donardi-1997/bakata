# CS-1B-3i - sesion en el host PROD por ssh -t -a: extraccion literal de docs/cs-1b-3i-host-install.md
# Origen: 1022509e (docs/cs-1b-3i-host-install.md)
# NO EJECUTAR sin GO escrito del propietario sobre el SHA exacto del documento y Full CI verde para ese mismo SHA.

HDIR="/home/ubuntu/.cs-1b-3i-<STAMP>"   # sustituir <STAMP>; las comillas evitan que < > se interpreten
set +o history 2>/dev/null || true
HISTFILE=/dev/null
export HISTFILE
umask 077
set -euo pipefail
ulimit -c 0
test "$(set -o | awk '$1 == "xtrace" { print $2 }')" = off || { echo 'STOP: xtrace activo'; exit 1; }
echo 'PASS xtrace off'
rc=0
sudo -n test ! -e /etc/bakata/host-agent-broker/pki/broker-client.key || rc=$?
test "$rc" -eq 0 || { echo "STOP: key ya existe o sudo -n falló (rc=$rc)"; exit 1; }
echo 'PASS key absent'
sudo -n install -d -m 0700 -o root -g root /etc/bakata/host-agent-broker || { echo 'STOP: install -d broker'; exit 1; }
sudo -n install -d -m 0700 -o root -g root /etc/bakata/host-agent-broker/pki || { echo 'STOP: install -d pki'; exit 1; }
test "$(sudo -n stat -c '%U:%G %a' /etc/bakata/host-agent-broker)" = 'root:root 700' || { echo 'STOP: padre broker'; exit 1; }
test "$(sudo -n stat -c '%U:%G %a' /etc/bakata/host-agent-broker/pki)" = 'root:root 700' || { echo 'STOP: pki'; exit 1; }
echo 'PASS dirs root:root 700'

sudo -n bash -c "umask 077; exec openssl pkey -in '$HDIR/broker-client.key.pem' -out /etc/bakata/host-agent-broker/pki/broker-client.key"

sudo -n chown root:root /etc/bakata/host-agent-broker/pki/broker-client.key
sudo -n chmod 0600 /etc/bakata/host-agent-broker/pki/broker-client.key
sudo -n stat -c '%U:%G %a %n' /etc/bakata/host-agent-broker/pki/broker-client.key
# esperado: root:root 600 /etc/bakata/host-agent-broker/pki/broker-client.key
test "$(sudo -n stat -c '%U:%G %a' /etc/bakata/host-agent-broker/pki/broker-client.key)" = 'root:root 600' || { echo 'STOP: modo/propietario de la clave'; exit 1; }
test "$(sudo -n head -1 /etc/bakata/host-agent-broker/pki/broker-client.key)" = '-----BEGIN PRIVATE KEY-----' || { echo 'STOP: clave aún cifrada o inválida'; exit 1; }
echo 'PASS key decrypted'

sudo -n install -m 0400 -o root -g root "$HDIR/broker-ca.pem" /etc/bakata/host-agent-broker/pki/broker-ca.pem || { echo 'STOP: install broker-ca.pem'; exit 1; }
sudo -n install -m 0400 -o root -g root "$HDIR/broker-client.pem" /etc/bakata/host-agent-broker/pki/broker-client.pem || { echo 'STOP: install broker-client.pem'; exit 1; }

sudo -n bash -s <<'ROOT'
set -eu
LC_ALL=C
export LC_ALL
for d in /etc /etc/bakata /etc/bakata/host-agent-broker /etc/bakata/host-agent-broker/pki; do
  test -d "$d"
  test ! -L "$d"
  stat -c '%U:%G %a %n' "$d"
done
# esperado:
# root:root 755 /etc
# root:root <sin w de grupo/otros> /etc/bakata
# root:root <sin w de grupo/otros> /etc/bakata/host-agent-broker
# root:root 700 /etc/bakata/host-agent-broker/pki
test "$(stat -c '%U:%G' /etc/bakata/host-agent-broker/pki)" = root:root
test "$(stat -c '%a' /etc/bakata/host-agent-broker/pki)" = 700
for d in /etc/bakata /etc/bakata/host-agent-broker; do
  test -z "$(find "$d" -maxdepth 0 -perm /022)"
done
test "$(stat -c '%U:%G %a' /etc/bakata/host-agent-broker/pki/broker-ca.pem)" = 'root:root 400'
test "$(stat -c '%U:%G %a' /etc/bakata/host-agent-broker/pki/broker-client.pem)" = 'root:root 400'
test "$(stat -c '%U:%G %a' /etc/bakata/host-agent-broker/pki/broker-client.key)" = 'root:root 600'
echo 'PASS parent and modes'
ROOT

sudo -n bash -s <<'ROOT'
set -eu
LC_ALL=C
export LC_ALL
cd /etc/bakata/host-agent-broker/pki
test -d . && test ! -L .
for f in broker-ca.pem broker-client.pem broker-client.key; do
  test -f "$f"
  test ! -L "$f"
done

openssl verify -purpose sslclient -CAfile broker-ca.pem broker-client.pem
# esperado exacto: broker-client.pem: OK

FP=$(openssl x509 -in broker-client.pem -noout -fingerprint -sha256 | cut -d= -f2 | tr -d ':' | tr '[:lower:]' '[:upper:]')
test "$FP" = FC1C842FB6F31688A6F59B096295EEF18C16C8E6A9FB7E4058A515D52B5E827E
echo "PASS leaf fingerprint $FP"

test "$(openssl x509 -in broker-client.pem -noout -subject -nameopt RFC2253)" = 'subject=CN=bakata-host-agent-broker-bakata-prod-4gb'
echo 'PASS CN'

openssl x509 -in broker-client.pem -noout -ext basicConstraints
# esperado: X509v3 Basic Constraints: critical
#             CA:FALSE
openssl x509 -in broker-client.pem -noout -ext basicConstraints | grep -Eq '^[[:space:]]*CA:FALSE$'
! openssl x509 -in broker-client.pem -noout -ext basicConstraints | grep -q 'CA:TRUE'
echo 'PASS CA:FALSE'

openssl x509 -in broker-client.pem -noout -ext extendedKeyUsage
# esperado: X509v3 Extended Key Usage:
#             TLS Web Client Authentication
test "$(openssl x509 -in broker-client.pem -noout -ext extendedKeyUsage | sed -e '1d' | tr -d '[:space:]')" = 'TLSWebClientAuthentication'
echo 'PASS EKU clientAuth'

CERT_PUB=$(openssl x509 -in broker-client.pem -pubkey -noout | openssl pkey -pubin -outform DER | openssl dgst -sha256 | awk '{print $NF}')
KEY_PUB=$(openssl pkey -in broker-client.key -pubout -outform DER < /dev/null | openssl dgst -sha256 | awk '{print $NF}')
test "$CERT_PUB" = "$KEY_PUB"
echo "PASS key/cert public match $CERT_PUB"

openssl pkey -in broker-client.key -noout -check < /dev/null
echo 'PASS key parses unencrypted'

openssl x509 -in broker-ca.pem -noout -subject -nameopt RFC2253
# registrar (el nombre de la CA no se fija en este contrato)
openssl x509 -in broker-ca.pem -noout -ext basicConstraints | grep -q 'CA:TRUE'
echo 'PASS CA TRUE'

openssl x509 -in broker-client.pem -noout -serial -dates -issuer -subject -fingerprint -sha256
openssl x509 -in broker-ca.pem -noout -fingerprint -sha256
ROOT

if [ -x /etc/bakata/host-agent-broker/pki ]; then echo 'STOP: pki atravesable por no-root'; exit 1; fi
echo 'PASS pki not traversable'
if [ -r /etc/bakata/host-agent-broker/pki/broker-client.key ]; then echo 'STOP: clave legible por no-root'; exit 1; fi
echo 'PASS key not readable'
# esperado: ambas líneas PASS

rm -f -- "$HDIR/broker-client.key.pem"
case "$HDIR" in /home/ubuntu/.cs-1b-3i-*) ;; *) echo 'STOP'; exit 1 ;; esac
rm -rf -- "$HDIR"
test ! -e "$HDIR" || { echo 'STOP: temporal del host presente'; exit 1; }
echo 'PASS host temp removed'
exit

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
