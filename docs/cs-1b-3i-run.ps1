# CS-1B-3i - parte local (Windows/PowerShell): extraccion literal de docs/cs-1b-3i-host-install.md
# Origen: 1022509e (docs/cs-1b-3i-host-install.md). SHA OPERATIVO: 14be6b07 (candidato con Full CI); SHA DOCUMENTAL: commit de estos scripts.
# Las lineas 13-14 comparan el HEAD del worktree operativo con GO_SHA: ejecutar desde el worktree del candidato 14be6b07, no desde el documental. NO EJECUTAR sin GO escrito del propietario sobre el SHA OPERATIVO exacto y Full CI verde para ese mismo SHA.

$LocalScript = @'
GO_SHA="14be6b079c30febbcbf40f6d8b53effc20ce8407"
GO_REF="recovery/prod-ssm-exit"
CI_SHA="14be6b079c30febbcbf40f6d8b53effc20ce8407"
CI_REF="https://github.com/donardi-1997/bakata/actions/runs/50309840182"
for v in "$GO_SHA" "$GO_REF" "$CI_SHA" "$CI_REF"; do
  case "$v" in ''|*'<'*|*'>'*) echo 'STOP: dato de autorización sin sustituir'; exit 1 ;; esac
done
test "$(git rev-parse HEAD)" = "$GO_SHA" || { echo 'STOP: HEAD no es el SHA autorizado'; exit 1; }
test "$CI_SHA" = "$GO_SHA" || { echo 'STOP: Full CI no es del SHA exacto'; exit 1; }
test -z "$(git status --porcelain)" || { echo 'STOP: árbol con cambios locales'; exit 1; }
echo "PASS authorization GO=$GO_SHA CI=$CI_REF"

set -eu
umask 077
LROOT="$HOME/.bakata-cs-1b-3i"
EV="$LROOT/evidence"
STAGE="$LROOT/stage"
KH="$LROOT/known_hosts"
LHOST=98.86.5.107
LUSER=ubuntu
LKEY="$HOME/.ssh/LightsailDefaultKey-us-east-1.pem"
PIN=SHA256:9JM9BqKAhO1NDg5EysCQzZtdIRyQUYuksOibvCf38JI
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
HDIR="/home/ubuntu/.cs-1b-3i-$STAMP"

mkdir -m 0700 -p "$LROOT" "$EV" "$STAGE"
test "$(stat -c '%a' "$LROOT")" = 700
test "$(stat -c '%a' "$EV")" = 700
test "$(stat -c '%a' "$STAGE")" = 700

ssh -V
openssl version
openssl x509 -help 2>&1 | grep -q -- '-ext'   # si falla: STOP, openssl sin -ext

if [ ! -e "$KH" ]; then
  ssh-keyscan -T 10 -t ed25519 98.86.5.107 > "$KH.scan" 2> "$KH.scan.err"
  test "$(grep -c . "$KH.scan")" -eq 1
  ssh-keygen -lf "$KH.scan"
  # esperado exacto: 256 SHA256:9JM9BqKAhO1NDg5EysCQzZtdIRyQUYuksOibvCf38JI 98.86.5.107 (ED25519)
  test "$(ssh-keygen -lf "$KH.scan" | awk '{print $2}')" = "$PIN"
  mv "$KH.scan" "$KH"
  chmod 0600 "$KH"
fi
test "$(grep -c . "$KH")" -eq 1
test "$(ssh-keygen -lf "$KH" | awk '{print $2}')" = "$PIN"
ssh-keygen -lf "$KH"
# esperado: 256 SHA256:9JM9BqKAhO1NDg5EysCQzZtdIRyQUYuksOibvCf38JI 98.86.5.107 (ED25519)

lssh() {
  ssh -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$KH" \
      -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=15 \
      -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no \
      -i "$LKEY" "$LUSER@$LHOST" "$@"
}
lscp() {
  scp -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$KH" \
      -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=15 \
      -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no \
      -i "$LKEY" "$@"
}

test -f "$LKEY"
test ! -L "$LKEY"
case "$(stat -c '%a' "$LKEY")" in
  600|400) ;;
  *) echo 'STOP: permisos de la clave SSH distintos de 600/400'; exit 1 ;;
esac
test "$(lssh 'id -un')" = ubuntu
test "$(lssh 'hostname -s')" = ip-172-26-7-217
lssh 'id -un; hostname -s; uname -sr; date -u +%FT%TZ'
# esperado:
# ubuntu
# ip-172-26-7-217
# Linux ... (registrar)
# ...Z

lssh 'sudo -n test -f /var/lib/amazon/ssm/registration && sudo -n test ! -L /var/lib/amazon/ssm/registration'
lssh 'sudo -n cat /var/lib/amazon/ssm/registration' > "$EV/registration.json"
test -s "$EV/registration.json"
test "$(grep -c 'ManagedInstanceID' "$EV/registration.json")" -eq 1
test "$(grep -c '"Region"' "$EV/registration.json")" -eq 1
NODE=$(sed -n 's/.*"ManagedInstanceID"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$EV/registration.json")
REGION=$(sed -n 's/.*"Region"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$EV/registration.json")
test "$NODE" = mi-00a0a0f9c8820db5c
test "$REGION" = us-east-1
printf 'PASS registration node=%s region=%s\n' "$NODE" "$REGION"
# esperado exacto: PASS registration node=mi-00a0a0f9c8820db5c region=us-east-1

test -s "$EV/custody-ack.txt" || { echo 'STOP: copia offline custodiada sin confirmar'; exit 1; }
for f in broker-ca.pem broker-client.pem broker-client.key.pem; do
  test -f "$STAGE/$f"
  test ! -L "$STAGE/$f"
done
test "$(grep -c '^-----BEGIN ENCRYPTED PRIVATE KEY-----$' "$STAGE/broker-client.key.pem")" -eq 1
test "$(grep -c '^-----BEGIN PRIVATE KEY-----$' "$STAGE/broker-client.key.pem")" -eq 0
test -z "$(grep -RIl -- 'BEGIN PRIVATE KEY' "$LROOT" || true)"
# esperado: sin salida (no hay ninguna clave privada en claro en $LROOT)

openssl verify -purpose sslclient -CAfile "$STAGE/broker-ca.pem" "$STAGE/broker-client.pem"
# esperado: .../broker-client.pem: OK
test "$(openssl x509 -in "$STAGE/broker-client.pem" -noout -fingerprint -sha256 | cut -d= -f2 | tr -d ':' | tr '[:lower:]' '[:upper:]')" = FC1C842FB6F31688A6F59B096295EEF18C16C8E6A9FB7E4058A515D52B5E827E
test "$(openssl x509 -in "$STAGE/broker-client.pem" -noout -subject -nameopt RFC2253)" = "subject=OU=Host Agent Broker,O=Bakata,CN=bakata-host-agent-broker-bakata-prod-4gb"
openssl x509 -in "$STAGE/broker-ca.pem" -noout -subject -issuer -fingerprint -sha256
# registrar en evidencia

if lssh "test -e '$HDIR'"; then
  echo "STOP: $HDIR ya existe"; exit 1
else
  rc=$?
  test "$rc" -eq 1 || { echo "STOP: SSH falló (rc=$rc)"; exit 1; }
fi
echo 'PASS hdir absent'
lssh "umask 077; mkdir -m 0700 '$HDIR'"
lssh "stat -c '%U:%G %a %F %n' '$HDIR'"
# esperado: ubuntu:ubuntu 700 directory /home/ubuntu/.cs-1b-3i-<STAMP>
lssh "test ! -L '$HDIR'"

lscp "$STAGE/broker-ca.pem" "$STAGE/broker-client.pem" "$STAGE/broker-client.key.pem" \
     "ubuntu@98.86.5.107:$HDIR/"
lssh "chmod 0600 '$HDIR'/*; stat -c '%U:%G %a %F %n' '$HDIR'/*"
# esperado, tres líneas: ubuntu:ubuntu 600 regular file ... (broker-ca.pem, broker-client.pem, broker-client.key.pem)

( cd "$STAGE" && sha256sum broker-ca.pem broker-client.pem broker-client.key.pem ) > "$EV/transfer.sha256"
lssh "cd '$HDIR' && sha256sum -c -" < "$EV/transfer.sha256"
# esperado:
# broker-ca.pem: OK
# broker-client.pem: OK
# broker-client.key.pem: OK

# contenido exacto de $HDIR: solo los tres ficheros transferidos
actual=$(lssh "cd '$HDIR' && find . -mindepth 1 -maxdepth 1 -printf '%f\n' | sort")
expected=$(printf '%s\n' broker-ca.pem broker-client.pem broker-client.key.pem | sort)
test "$actual" = "$expected" || { echo "STOP: contenido de $HDIR distinto del esperado"; exit 1; }
echo 'PASS hdir contents exact'

ssh -t -a -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$KH" \
    -o IdentitiesOnly=yes -o ConnectTimeout=15 \
    -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no \
    -o ForwardAgent=no -i "$LKEY" ubuntu@98.86.5.107

test -s "$EV/custody-ack.txt" || { echo 'STOP: copia offline custodiada sin confirmar'; exit 1; }
case "$STAGE" in "$HOME"/.bakata-cs-1b-3i/stage) ;; *) echo 'STOP'; exit 1 ;; esac
rm -rf -- "$STAGE"
test ! -e "$STAGE" || { echo 'STOP: temporal local presente'; exit 1; }
echo 'PASS local stage removed'
'@

$tmp = Join-Path $env:TEMP 'cs-1b-3i-local.sh'
[System.IO.File]::WriteAllText($tmp, $LocalScript.Replace("`r`n", "`n"), [System.Text.UTF8Encoding]::new($false))
$wslTmp = '/mnt/' + $tmp.Substring(0, 1).ToLowerInvariant() + $tmp.Substring(2).Replace('\', '/')
& wsl bash $wslTmp
$rc = $LASTEXITCODE
if ($rc -eq 0) { Remove-Item -LiteralPath $tmp -Force } else { Write-Warning "bash rc=$rc; script conservado en $tmp" }
exit $rc

