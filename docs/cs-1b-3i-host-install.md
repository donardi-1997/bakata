# CS-1B-3i — Instalación del certificado cliente del broker en el host PROD por SSH existente

Estado: **procedimiento literal propuesto. NO ejecutado por este documento.**
Cuenta `765761474007`, región `us-east-1`, host PROD `bakata-prod-4gb`
(`98.86.5.107`). Este CS produce **solo este documento**.

🔒 La ejecución exige GO escrito del propietario sobre el SHA exacto de este
documento con Full CI verde, y el registro de GitHub correspondiente. Sin eso
no se abre ninguna sesión SSH con propósito de instalación.

**Delimitación:** este acto instala el certificado cliente del broker y su CA
en el host. **No** activa el broker, **no** instala units, **no** toca SSM y
**no** cierra C8 (§5).

## 0. Hechos fijados, alcance y CERO SSM

| Dato | Valor literal |
|---|---|
| Cuenta AWS | `765761474007` |
| Región | `us-east-1` |
| Host PROD | `bakata-prod-4gb` / `98.86.5.107` |
| Usuario SSH existente | `ubuntu` |
| Clave SSH existente | `~/.ssh/LightsailDefaultKey-us-east-1.pem` |
| Host key fijada (ED25519) | `SHA256:9JM9BqKAhO1NDg5EysCQzZtdIRyQUYuksOibvCf38JI` |
| Hostname esperado | `ip-172-26-7-217` |
| Nodo esperado (solo fichero local) | `mi-00a0a0f9c8820db5c` |
| Directorio PKI | `/etc/bakata/host-agent-broker/pki` |
| Huella SHA-256 de `broker-client.pem` | `FC1C842FB6F31688A6F59B096295EEF18C16C8E6A9FB7E4058A515D52B5E827E` |
| CN de `broker-client.pem` | `bakata-host-agent-broker-bakata-prod-4gb` |

Ficheros que instala este procedimiento, y ningún otro:

| Ruta | Propietario | Modo |
|---|---|---|
| `/etc/bakata/host-agent-broker/pki/` | `root:root` | `0700` |
| `/etc/bakata/host-agent-broker/pki/broker-ca.pem` | `root:root` | `0400` |
| `/etc/bakata/host-agent-broker/pki/broker-client.pem` | `root:root` | `0400` |
| `/etc/bakata/host-agent-broker/pki/broker-client.key` | `root:root` | `0600` |

Los modos son los que exige `validate_broker_pki_custody`
(`infra/host-agent/host_agent_credentials.py:457-461`): certificado y ancla de
confianza `0400`/`0600`, clave `0600`.

### 0.1 CERO SSM (cláusula explícita)

**CERO SSM.** Este procedimiento no usa AWS CLI, no usa la API de SSM
(`ssm:*`, `ssmmessages:*`, `ec2messages:*`), no usa `SendCommand`, no usa
`StartSession`, no usa `DescribeInstanceInformation` y no usa SSM Agent como
canal. La única lectura del nodo es el fichero local
`/var/lib/amazon/ssm/registration` por la SSH existente de §1.

Si en cualquier paso aparece un comando `aws`, una consulta a la API de SSM,
una sesión de Session Manager o una dependencia del agente SSM: **STOP**.
El servicio `amazon-ssm-agent` no se arranca, no se para, no se enmascara y no
se modifica en este procedimiento.

### 0.2 Fuera de alcance

- No se crean claves SSH, usuarios, reglas de firewall ni puertos.
- No se crean roles, perfiles, anchors ni políticas IAM; no se consulta AWS.
- No se instalan ni habilitan units de systemd.
- No se crea ni modifica `broker.json`.
- No se toca `/etc/bakata/runtime-consumes-current` ni el runtime desplegado.
- No se enmascara SSM ni se declara C8 cerrado (§5).

## 1. Precondiciones e identidad

### 1.1 Autorización escrita GO y Full CI (antes de abrir SSH)

No se abre ninguna sesión SSH con propósito de instalación sin GO escrito del
propietario sobre el SHA exacto de este documento y Full CI verde para ese
mismo SHA, con su registro de GitHub. Se sustituyen los valores literalmente;
no se interpretan:

```bash
GO_SHA="<SHA git autorizado por el GO escrito>"
GO_REF="<referencia del registro GitHub del GO>"
CI_SHA="<SHA git del Full CI verde>"
CI_REF="<run/URL del Full CI>"
for v in "$GO_SHA" "$GO_REF" "$CI_SHA" "$CI_REF"; do
  case "$v" in ''|*'<'*|*'>'*) echo 'STOP: dato de autorización sin sustituir'; exit 1 ;; esac
done
test "$(git rev-parse HEAD)" = "$GO_SHA" || { echo 'STOP: HEAD no es el SHA autorizado'; exit 1; }
test "$CI_SHA" = "$GO_SHA" || { echo 'STOP: Full CI no es del SHA exacto'; exit 1; }
test -z "$(git status --porcelain)" || { echo 'STOP: árbol con cambios locales'; exit 1; }
echo "PASS authorization GO=$GO_SHA CI=$CI_REF"
```

Si falta cualquiera de los cuatro datos, si el GO no cubre el SHA actual, si
el Full CI no es de ese mismo SHA o si el árbol tiene cambios locales: **STOP**
sin abrir SSH. `CI_REF` no se valida en el bloque: lo verifica manualmente el
propietario contra el run/URL del Full CI.

### 1.2 Estación local

Sesión local **bash** (WSL Ubuntu recomendado; Git Bash solo si `ssh`, `scp`,
`openssl` y `sed` son los esperados y aceptan las rutas POSIX). La clave SSH no
se copia, no se mueve y no se imprime.

```bash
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
```

`$STAMP` y `$HDIR` se sustituyen literalmente en todos los pasos siguientes.
No se usan globs ni «el directorio más reciente».

### 1.3 Host key fijada

La conocida solo puede contener la clave fijada. Nunca se acepta
`StrictHostKeyChecking=no`, `accept-new` ni `UserKnownHostsFile=/dev/null`.

```bash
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
```

Si `$KH` ya existe con otra huella o con más de una línea: **STOP**. No se
borra ni se reescribe la entrada existente.

Funciones fijas (mismas opciones en SSH y SCP; sin agente reenviado):

```bash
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
```

### 1.4 Clave e identidad SSH

```bash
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
```

Si `id -un` no es `ubuntu` o `hostname -s` no es `ip-172-26-7-217`: **STOP**.
No se prueba otra IP, otro nombre ni otro usuario.

### 1.5 Nodo y región: solo el fichero local por SSH

El nodo **no se consulta a la API**. Se lee únicamente
`/var/lib/amazon/ssm/registration` en el host:

```bash
lssh 'test -f /var/lib/amazon/ssm/registration && test ! -L /var/lib/amazon/ssm/registration'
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
```

Si `sudo -n` pide contraseña, el fichero no existe, no es regular, es symlink,
el nodo o la región no coinciden, o hay más de una ocurrencia: **STOP**.
No se usa `registration.backup`, no se usa CloudTrail y no se usa ningún
`aws ssm describe-instance-information`.

La cuenta `765761474007` es un hecho del expediente autorizado: no se consulta
AWS para verificarla en este procedimiento.

## 2. Transferencia

### 2.1 Material de entrada y comprobación previa

En `$STAGE` están, procedentes de la custodia offline de la CA, exactamente:

- `broker-ca.pem` — certificado público de la CA (PEM).
- `broker-client.pem` — certificado público de la hoja (PEM).
- `broker-client.key.pem` — clave privada de la hoja **aún cifrada** (PKCS#8,
  PEM `BEGIN ENCRYPTED PRIVATE KEY`).

Custodia (cláusulas vinculantes):

- **No se regenera** el material ya emitido (CA, hoja ni clave). Si falta o no
  coincide, **STOP** y se vuelve a la custodia offline: no se emiten una CA ni
  una hoja nuevas en este acto.
- La **copia offline custodiada** se confirma por escrito **antes** de
  cualquier `rm -rf "$STAGE"` (§4.5, §6.2): `$EV/custody-ack.txt` registra
  fecha UTC, custodio y referencia del soporte, sin secretos. Sin esa
  confirmación no se borra el temporal local.
- La **passphrase** llega por un canal **distinto** del que transporta el blob
  cifrado `broker-client.key.pem`: nunca en el mismo soporte, mensaje,
  directorio ni entorno que el blob, y nunca se registra.

```bash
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
test "$(openssl x509 -in "$STAGE/broker-client.pem" -noout -subject -nameopt RFC2253)" = "subject=CN=bakata-host-agent-broker-bakata-prod-4gb"
openssl x509 -in "$STAGE/broker-ca.pem" -noout -subject -issuer -fingerprint -sha256
# registrar en evidencia
```

Si la clave no está cifrada, hay una clave en claro, la huella o el CN no
coinciden, o `openssl verify` falla: **STOP** sin tocar el host.

### 2.2 Directorio temporal en el host (0700)

```bash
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
```

No se usa `/tmp`, no se dejan ficheros sueltos en `/home/ubuntu` y no se usa
ningún otro directorio.

### 2.3 Copia por scp sobre la SSH fijada

```bash
lscp "$STAGE/broker-ca.pem" "$STAGE/broker-client.pem" "$STAGE/broker-client.key.pem" \
     "ubuntu@98.86.5.107:$HDIR/"
lssh "chmod 0600 '$HDIR'/*; stat -c '%U:%G %a %F %n' '$HDIR'/*"
# esperado, tres líneas: ubuntu:ubuntu 600 regular file ... (broker-ca.pem, broker-client.pem, broker-client.key.pem)
```

Integridad de la transferencia (solo hashes públicos o de la clave cifrada):

```bash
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
```

Cualquier `FAILED` o cualquier fichero extra en `$HDIR`: **STOP**. La clave SSH
del operador no se copia al host en ningún caso.

## 3. Descifrado (solo sesión interactiva)

### 3.1 Apertura de la sesión

Única forma permitida: `ssh -t -a` (tty forzado, agente no reenviado). Nunca
`ssh -A`, nunca una sesión no interactiva para descifrar.

```bash
ssh -t -a -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$KH" \
    -o IdentitiesOnly=yes -o ConnectTimeout=15 \
    -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no \
    -o ForwardAgent=no -i "$LKEY" ubuntu@98.86.5.107
```

Dentro de la sesión (bash del usuario `ubuntu`):

```bash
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
```

Si `set -x` está activo, si el historial no se puede desactivar, si
`broker-client.key` ya existe o si `sudo -n` falla: **STOP**.

### 3.2 Descifrado con el prompt de openssl

```bash
sudo -n bash -c "umask 077; exec openssl pkey -in '$HDIR/broker-client.key.pem' -out /etc/bakata/host-agent-broker/pki/broker-client.key"
```

Prompt esperado, y solo ese:

```text
Enter pass phrase for /home/ubuntu/.cs-1b-3i-<STAMP>/broker-client.key.pem:
```

La passphrase se escribe únicamente en ese prompt de `openssl`. Si aparece
cualquier otro prompt que la pida (sudo, ssh, read, shell), **STOP** sin
escribirla. Después del prompt:

```bash
sudo -n chown root:root /etc/bakata/host-agent-broker/pki/broker-client.key
sudo -n chmod 0600 /etc/bakata/host-agent-broker/pki/broker-client.key
sudo -n stat -c '%U:%G %a %n' /etc/bakata/host-agent-broker/pki/broker-client.key
# esperado: root:root 600 /etc/bakata/host-agent-broker/pki/broker-client.key
test "$(sudo -n stat -c '%U:%G %a' /etc/bakata/host-agent-broker/pki/broker-client.key)" = 'root:root 600' || { echo 'STOP: modo/propietario de la clave'; exit 1; }
test "$(sudo -n head -1 /etc/bakata/host-agent-broker/pki/broker-client.key)" = '-----BEGIN PRIVATE KEY-----' || { echo 'STOP: clave aún cifrada o inválida'; exit 1; }
echo 'PASS key decrypted'
```

### 3.3 Prohibiciones (FAIL de procedimiento, no interpretables)

- Prohibido `-passin`, `-passphrase`, `-pass`, `env:`, `file:` o `stdin` para
  la passphrase.
- Prohibido guardar la passphrase en una variable, fichero, here-doc,
  argumento, entorno o portapapeles.
- Prohibido `set -x` durante el descifrado.
- Prohibido cualquier historial (`HISTFILE` distinto de `/dev/null` o
  `set +o history` no aplicado).
- Prohibido copiar, imprimir o respaldar la clave descifrada fuera de
  `/etc/bakata/host-agent-broker/pki/broker-client.key`.
- Prohibido usar `tee`, `script`, `cat` de la clave o un segundo destino.
- Prohibido ejecutar el descifrado en una sesión sin tty (`ssh` sin `-t`).

Cualquier incumplimiento: **STOP**, tratar la clave como expuesta y aplicar §6.4.

## 4. Instalación y verificación

### 4.1 Instalación de los certificados públicos

Dentro de la misma sesión de §3:

```bash
sudo -n install -m 0400 -o root -g root "$HDIR/broker-ca.pem" /etc/bakata/host-agent-broker/pki/broker-ca.pem || { echo 'STOP: install broker-ca.pem'; exit 1; }
sudo -n install -m 0400 -o root -g root "$HDIR/broker-client.pem" /etc/bakata/host-agent-broker/pki/broker-client.pem || { echo 'STOP: install broker-client.pem'; exit 1; }
```

No se instala ningún otro fichero. No se toca `broker.json`.

**Nota de contrato.** El descriptor del broker en el runtime referencia
`trust_anchor: /etc/bakata/host-agent-broker/pki/broker-ca.pem`
(`infra/host-agent/host_agent_credentials.py:82`,
`infra/host-agent/broker-base-signer.template.json:17`), que es exactamente el
nombre que instala este procedimiento. No se crean copias adicionales ni
symlinks.

### 4.2 Verificación del padre y de los permisos

```bash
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
```

### 4.3 Verificación criptográfica e identidad de la hoja

```bash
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
```

Comprobación de no-legibilidad por un usuario sin privilegios (fuera de sudo):

```bash
if [ -x /etc/bakata/host-agent-broker/pki ]; then echo 'STOP: pki atravesable por no-root'; exit 1; fi
echo 'PASS pki not traversable'
if [ -r /etc/bakata/host-agent-broker/pki/broker-client.key ]; then echo 'STOP: clave legible por no-root'; exit 1; fi
echo 'PASS key not readable'
# esperado: ambas líneas PASS
```

Cualquier desviación (huella, CN, `CA:TRUE`, EKU distinto de `clientAuth`
exacto, `verify` fallido, clave/certificado sin coincidencia, clave aún
cifrada, o lectura por no-root): **STOP** y §6.

### 4.4 Evidencia pública a registrar

Registrar en el expediente: serial, `notBefore`/`notAfter`, issuer, subject,
huella SHA-256 de la hoja y de la CA, digest de la clave pública común, y las
salidas `PASS` anteriores. **Nunca** registrar la clave privada, la passphrase
ni un hash de la clave privada.

### 4.5 Borrado del blob y del temporal

Al terminar la verificación, dentro de la misma sesión:

```bash
rm -f -- "$HDIR/broker-client.key.pem"
case "$HDIR" in /home/ubuntu/.cs-1b-3i-*) ;; *) echo 'STOP'; exit 1 ;; esac
rm -rf -- "$HDIR"
test ! -e "$HDIR" || { echo 'STOP: temporal del host presente'; exit 1; }
echo 'PASS host temp removed'
exit
```

En la estación local:

```bash
test -s "$EV/custody-ack.txt" || { echo 'STOP: copia offline custodiada sin confirmar'; exit 1; }
case "$STAGE" in "$HOME"/.bakata-cs-1b-3i/stage) ;; *) echo 'STOP'; exit 1 ;; esac
rm -rf -- "$STAGE"
test ! -e "$STAGE" || { echo 'STOP: temporal local presente'; exit 1; }
echo 'PASS local stage removed'
```

El directorio de evidencia `$EV` solo contiene material público y el registro
de la sesión; se conserva.

## 5. Separación de C8

**Este acto NO cierra C8.** C8 es «Recuperación/emergencia con SSM» y sigue
**pendiente** en la matriz de dependencias (`docs/host-agent-pull-dependency-matrix.md:37`:
`diseño NO-GO hasta acreditar; 8 decisiones del propietario sin respuesta`).

El contrato de C8 no está numerado literalmente «C8» en
`host-pull-closeout-and-recovery.md`: su sección operativa es
`## 5. Recuperación independiente antes de enmascarar SSM (P1-9)`. Citas por
línea de `14be6b07:docs/host-pull-closeout-and-recovery.md` (idéntico en el
worktree `prod-ssm-exit-recovery`):

- Líneas 291-294: «SSM PROD no se detiene ni se enmascara hasta que este
  procedimiento esté acreditado y firmado. No hay canal acreditado hoy: el
  inventario del 2026-12-18 no prueba SSH, consola ni custodia de claves, y el
  nodo solo es alcanzable por SSM.»
- Línea 298: «| Titular | Persona con nombre y un suplente, designados por
  escrito por el propietario; no el firmante del acto A-12 final ni el
  implementador del cambio. Sin titular y suplente vigentes no hay GO. |»
- Línea 299: «| RTO | Decisión del propietario por escrito antes del ensayo.
  Propuesta de partida (no vinculante hasta ratificarla): acceso de gestión al
  host ≤ 30 min desde la alerta y vuelta a SSM o rollback verificado ≤ 60 min. |»
- Línea 300: «| Canal | Al menos uno independiente de SSM, de Roles Anywhere y
  del Host Agent: SSH con clave en custodia offline o el SSH por navegador de
  la consola Lightsail con identidad IAM que no dependa de
  `BakataProdSSMRole`. […] |»
- Línea 304: «| Gate | Un RTO incumplido, un canal que dependa de SSM, un
  titular sin suplente o un ensayo sin acta es STOP del bloque 11
  (enmascarado). |»

Estado documentado hoy:

| Elemento | Estado | Efecto |
|---|---|---|
| Titular | **Ardi** | Nombrado |
| Suplente | **pendiente** (sin nombre) | **STOP de C8**: no hay GO |
| RTO | **60 min** (acceso ≤ 30 min; vuelta a SSM o rollback verificado ≤ 60 min) | Decisión del propietario; ratificar por escrito |
| Ensayo de rescate y acta firmada | pendientes | Sin C8 |

**Determinación:** el contrato **no permite una excepción temporal explícita**.
Exige **suplente nombrado**: línea 298 («Sin titular y suplente vigentes no hay
GO») y línea 304 («un titular sin suplente […] es STOP del bloque 11
(enmascarado)»). Una excepción solo sería posible modificando el contrato y su
SHA autorizado, no interpretándolo.

Además:

- Ardi no puede ser la firmante del acto A-12 final ni la implementadora del
  cambio (línea 298); si lo es, **STOP** y se designa otro titular.
- Este procedimiento no es el ensayo de rescate (línea 301) ni produce el acta
  firmada de titular y propietario (línea 302), así que no acredita el canal.
- Que la SSH de §1 funcione para instalar el certificado **no** acredita C8:
  el contrato exige el procedimiento acreditado y firmado (líneas 291-294).
- Mientras el suplente no esté nombrado y el ensayo no tenga acta: **no se
  enmascara SSM** y C8 sigue NO-GO.

## 6. Reversión

Se ejecuta si la instalación falla, si la verificación no es concluyente o si se
sospecha exposición. También es el estado final que debe probarse antes de
cualquier reintento.

### 6.1 Congelación y ausencia de marcador/units activas

```bash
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
```

Si alguna unit está activa/habilitada, si el socket existe, si el marcador de
activación está presente o si hay un proceso del broker: **STOP**. No se borra
la PKI bajo un broker vivo.

### 6.2 Retirada de la PKI y temporales

```bash
sudo -n rm -rf -- /etc/bakata/host-agent-broker/pki
sudo -n test ! -e /etc/bakata/host-agent-broker/pki || { echo 'STOP: pki presente'; exit 1; }
echo 'PASS pki removed'

case "$HDIR" in /home/ubuntu/.cs-1b-3i-*) ;; *) echo 'STOP'; exit 1 ;; esac
rm -f -- "$HDIR/broker-client.key.pem"
rm -rf -- "$HDIR"
test ! -e "$HDIR" || { echo 'STOP: temporal del host presente'; exit 1; }
echo 'PASS host temp removed'

test -s "$EV/custody-ack.txt" || { echo 'STOP: copia offline custodiada sin confirmar'; exit 1; }
case "$STAGE" in "$HOME"/.bakata-cs-1b-3i/stage) ;; *) echo 'STOP'; exit 1 ;; esac
rm -rf -- "$STAGE"
test ! -e "$STAGE" || { echo 'STOP: temporal local presente'; exit 1; }
echo 'PASS local stage removed'
```

No se borran en este paso: `broker.json`, las units, `/etc/bakata` ni la
evidencia. Si `broker.json` o las units existen, su retirada es otro CS.

### 6.3 Serial: nunca se reutiliza

Antes de borrar la hoja, registrar su serial en el expediente. El serial
retirado **no se reutiliza nunca**: la CA emite con el siguiente valor de su
fichero de serial custodiado y no se restaura un `CAserial` anterior. Un
reintento usa clave y serial nuevos.

### 6.4 Exposición: revocar y reemitir

Si la clave descifrada fue legible por otro usuario, si el blob salió del
directorio 0700, si la passphrase pudo quedar registrada o si un modo/propietario
fue inesperado:

1. **STOP** inmediato; no seguir instalando ni verificando.
2. Conservar la evidencia pública (stat, logs saneados, hora UTC) sin copiar la
   clave ni la passphrase.
3. Tratar la hoja como comprometida: reemitir con **clave y serial nuevos**;
   revocar la anterior por la vía autorizada de
   `docs/host-agent-signer-accreditation.md` §1.8 (deshabilitar perfil/anchor o
   CRL), que es un acto separado con su propia autorización.
4. `shred` **no es un control fiable** en ext4 (journaling), SSD (wear leveling)
   ni copy-on-write: no se declara destrucción por ejecutar `shred`. La
   destrucción real de una clave expuesta es la revocación más la reemisión, y
   el borrado del blob cifrado es suficiente solo para el material cifrado.

## 7. Criterios STOP y evidencia de cierre

### 7.1 STOP (cualquiera aborta y no se declara PASS)

- La host key observada no es `SHA256:9JM9BqKAhO1NDg5EysCQzZtdIRyQUYuksOibvCf38JI`,
  o `known_hosts` tiene más de una entrada.
- La clave SSH es symlink o tiene permisos distintos de `600`/`400`.
- `id -un` ≠ `ubuntu` o `hostname -s` ≠ `ip-172-26-7-217`.
- `/var/lib/amazon/ssm/registration` ausente, no regular, symlink, ilegible;
  nodo ≠ `mi-00a0a0f9c8820db5c`; región ≠ `us-east-1`; más de una ocurrencia.
- Se necesita o se usa AWS CLI, API SSM, Session Manager, `SendCommand` o el
  agente SSM para cualquier comprobación.
- Falta el GO escrito, `HEAD` no es el SHA autorizado, el Full CI no es de ese
  SHA o el árbol tiene cambios locales (§1.1).
- La copia offline custodiada no está confirmada antes de borrar `$STAGE`
  (§2.1, §4.5, §6.2).
- `$HDIR` ya existe, su propietario/modo no es `ubuntu:ubuntu 700`, o hay
  ficheros extra.
- El hash transferido no coincide (`sha256sum -c` con `FAILED`).
- `broker-client.key.pem` no es exactamente PKCS#8 cifrado, o hay una clave
  privada en claro en `$LROOT`.
- `openssl verify` falla; huella ≠
  `FC1C842FB6F31688A6F59B096295EEF18C16C8E6A9FB7E4058A515D52B5E827E`;
  CN ≠ `bakata-host-agent-broker-bakata-prod-4gb`; `CA:TRUE`; EKU distinto de
  `clientAuth` exacto; clave y certificado no coinciden; la clave sigue cifrada.
- `pki/` o `broker-client.key` ya existen con contenido inesperado, o el padre
  tiene escritura de grupo/otros.
- La passphrase se pide fuera del prompt de `openssl pkey`, se usa
  `-passin`/variable/`set -x`/historial, o viaja en el mismo soporte, mensaje,
  directorio o entorno que el blob cifrado.
- Un usuario no-root puede leer la clave o atravesar `pki/`.
- Al revertir: unit activa/habilitada, socket presente, marcador de activación
  presente o proceso del broker vivo.
- Sospecha de exposición de la clave o de la passphrase.
- Alguien pretende usar este acto para cerrar C8 o para enmascarar SSM sin
  suplente nombrado y sin ensayo con acta.

### 7.2 Evidencia de cierre

Acta compacta (sin secretos):

```text
CS-1B-3i
fecha UTC / operador:
autorización: GO del propietario + SHA de este documento + Full CI del SHA exacto
host key observada: SHA256:9JM9BqKAhO1NDg5EysCQzZtdIRyQUYuksOibvCf38JI
hostname: ip-172-26-7-217
registration: node=mi-00a0a0f9c8820db5c region=us-east-1 sha256=<hash público del fichero>
transferencia: broker-ca.pem OK / broker-client.pem OK / broker-client.key.pem OK
instalación:
  /etc/bakata/host-agent-broker/pki            root:root 700
  .../broker-ca.pem                           root:root 400  sha256=<hash>
  .../broker-client.pem                       root:root 400  sha256=<hash>  serial=<serial>
  .../broker-client.key                       root:root 600  (sin hash registrado)
custodia offline: copia confirmada antes de borrar $STAGE (ref <ref>)
openssl verify -purpose sslclient: broker-client.pem: OK
huella hoja SHA-256: FC1C842FB6F31688A6F59B096295EEF18C16C8E6A9FB7E4058A515D52B5E827E
CN: bakata-host-agent-broker-bakata-prod-4gb
basicConstraints: CA:FALSE
EKU: TLS Web Client Authentication
clave/cert: huella pública común <hex>
CA: subject=<subject> huella=<hex> basicConstraints CA:TRUE
no-root: pki no atravesable; clave no legible
temporales: host y local retirados
SSM/AWS: cero llamadas; agente SSM intacto
C8: NO cerrado (titular Ardi; suplente pendiente; RTO 60 min)
resultado: PASS / FAIL
incidencias:
```

Cualquier `FAIL`, `INCIERTO` o línea ausente no es PASS. El cierre exige además
que el SHA de este documento sea el autorizado y que el Full CI de ese SHA esté
verde.
