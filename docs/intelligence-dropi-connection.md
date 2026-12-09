# Intelligence — configuración de conexión Dropi

## Experiencia del administrador

Intelligence → Conexión Dropi. En HTTPS, con el broker privado instalado,
introducir nombre de tienda (p. ej. bakata.store) y token de integración en el campo password. El lector asigna internamente el ID local 1, nunca el ID de una tienda comercial; el token selecciona la cuenta del proveedor.
Guardar usa POST, capability manage_options, nonce y redirección 303. El token
no se almacena en opciones/transients, no se vuelve a renderizar, no se devuelve
en respuestas y no se transmite a Dropi. Solo se guarda el nombre no secreto de
tienda y un estado transitorio por administrador. El formulario permanece
deshabilitado sin HTTPS o socket accesible. No copiar tokens de Dropify.

Comprobar configuración consulta realmente Secrets Manager con DescribeSecret
(sin GetSecretValue) y confirma
que existe una versión AWSCURRENT única en el secreto fijo y corresponde a la
misma tienda. No equivale a autenticación con Dropi. Guardar por primera vez
crea el secreto; reemplazar exige checkbox explícito y misma tienda. Si la
respuesta es incierta, consultar estado antes de cualquier nuevo intento.
El botón de prueba real sigue deshabilitado hasta la revisión del launcher,
egreso, supervisión y autorización de captura.

## Límite de confianza y despliegue pendiente

El broker se ejecuta como usuario dedicado, fuera de WordPress, mediante
socket systemd root:www-data 0660 con comprobación SO_PEERCRED UID 33. Montar
solo el directorio /run/bakata-credential-broker en el contenedor WordPress
en modo read-only, nunca el socket Docker, credenciales AWS o el directorio
privado del lector. Comprobar UID/GID reales, no usar userns remap sin revisar
el peer UID. La interfaz no acepta URLs ni nombres/ARN de secretos arbitrarios.
El broker permite únicamente guardar y consultar metadatos de
bakata/research/dropify/intelligence en us-east-1, con el account ID fijado en
account.env. La descripción no secreta vincula el nombre de tienda y el ID local fijo 1; el broker rechaza cambios a otro nombre.
La estructura de SecretString es bakata-dropify-research-secret-v1, compatible
con SecretBinding/load_pinned. No activar rotación automática.

Crear una identidad AWS dedicada de escritura, mediante credenciales
temporales administradas y un SDK revisado/pinado en venv. Política mínima
secretsmanager:CreateSecret, secretsmanager:DescribeSecret,
secretsmanager:PutSecretValue sobre
arn:aws:secretsmanager:us-east-1:<account>:secret:bakata/research/dropify/intelligence-??????.
No GetSecretValue, ListSecrets, DeleteSecret ni wildcard general; no usar
credenciales administrativas permanentes. Revisar CreateSecret resource-level
autorización y pruebas IAM antes de aplicar. Configurar BAKATA_AWS_ACCOUNT_ID
y el proveedor de credenciales explícito; la unidad deshabilita IMDS.
El futuro lector tendrá una identidad separada solo de lectura, con ARN
y versión fijados, no el rol de escritura. Guardar una versión no autoriza
un piloto ni cambia la versión fijada de un piloto en curso.

Comprobar que Nginx/Apache/PHP, plugins, APM y WAF no registren cuerpos de
solicitud ni trazas de variables/secretos; HTTPS debe reflejarse correctamente
en is_ssl(). Excluir la pantalla de scripts de terceros y caché; WordPress
es parte del límite de confianza durante el POST y un administrador/plugin
comprometido podría interceptar el token. No prometemos que se pueda
borrar completamente de la memoria de PHP/Python. El socket no se expone
en HTTP. No guardar token en logs o GitHub; no pedirlo por chat.
Verificar el montaje, socket, servicio, IAM y el acceso HTTPS antes de
activar el formulario en producción. Revisar la identidad de todas las
instancias; no modificar QA.

## Validaciones

Pruebas unitarias PHP y Python con credencial sintética, estado, reemplazo,
nombre de tienda, ID interno fijo, error incierto y rechazo de campos extra. Prueba browser CI:
control de acceso, POST sin nonce denegado, campo password vacío, controles
deshabilitados sin HTTPS/socket. Falta una prueba integrada del socket con
broker y Secrets Manager (simulado y después real bajo IAM revisado).
No se creó ningún secreto, rol, montaje ni solicitud a Dropi en este PR.


## Activation gate and production-only mount

The form defaults to bakata.store. On both rendering and save it requires
HTTPS, PHP display_errors off and zend.exception_ignore_args on, a private
socket, and a successful metadata-only Secrets Manager check (configured or
missing). The gate makes no Dropi request and never reads SecretString.
A listening socket alone cannot enable token input. Replacement confirmation
appears only for an existing credential. The configured store name may be
changed only before creating the first credential.

Use the reviewed production-only overlay
`infra/research-worker/compose.credential-broker.yaml` with the existing
production Compose file, never on QA or CI. Install the reviewed PHP INI
file at /etc/bakata/credential-broker/wordpress-credential-security.ini
(root-owned, read-only) and the tmpfiles rule in /etc/tmpfiles.d/ before
mounting the directory. `scripts/deploy-production-dropi-overlay.sh` is the
ongoing production-only preflight/apply/rollback procedure. It always renders
both Compose files, uses the shared release lock and `--no-deps`, recreates
only WordPress, records image/container/volume IDs and config hashes, checks
MariaDB remains unchanged, verifies the read-only mounts and effective PHP
settings, and automatically falls back to the base Compose config if health
checks fail. Install the reviewed root-owned copy at
`/usr/local/sbin/bakata-deploy-dropi-overlay`; future WordPress deployments
must use this procedure. Never remove the protection overlay during a code
rollback. QA and CI must not use the overlay.

## Candidate-only IAM Roles Anywhere binding (not activated)

`infra/research-worker/candidate-dropi-identity.json` records the separate
candidate anchor `76815eb8-033f-4bdc-9fe3-552797737012`, profile
`0f0408cd-2908-4988-8640-9a0e34379230`, role
`BakataCandidateDropiCredentialWriter` and candidate public CA fingerprint
`f2d97e92047ab1b710336a0d53390bd621f6e2885e1a75e2480180d7d67c7d82`.
Both anchor and profile are disabled. The original anchor/profile/role remain
unchanged; no AWS credential, key or commercial token is in this manifest.

The candidate broker binds its explicit writer role to the separate name
`bakata/candidate/research/dropify/intelligence`. The production broker
keeps its existing fixed name and behavior. A candidate resource must be
preprovisioned by the authorized infrastructure operator with the expected
store description and environment=candidate tag, without any secret value.
The candidate role and session policy are intended to match
`candidate-dropi-writer-policy.json`: DescribeSecret and PutSecretValue
only, on the exact candidate ARN pattern and candidate resource tag.
CreateSecret, TagResource and UntagResource are not granted: AWS requires
TagResource when creating a tagged secret, so creation belongs to a
separate operator, not the writer. Missing resources fail closed; an empty
preprovisioned resource permits the first version but never creation by the
broker. No placeholder token is needed. No secret is provisioned by this
code change. No policy reconciliation or identity test is claimed here.

The broker defaults to the legacy writer role. The candidate is admitted
only by explicitly setting `BAKATA_WRITER_ROLE=BakataCandidateDropiCredentialWriter`;
other role names fail closed. Before activation reconcile both disabled AWS
identity policies, verify exact resource and tag boundaries and real STS
identity without writing the commercial token. Keep the socket disabled
until the runtime upgrade and complete acceptance are reviewed.

## IAM Roles Anywhere identity and lifecycle

Production account `765761474007`, region `us-east-1`. Reuse the existing
IAM role `BakataIntelligenceDropiCredentialWriter`,
Roles Anywhere profile `e5a80157-c8df-4b11-9122-39e88e578d4d`, and trust
anchor `322e98c1-4369-4b1e-a189-28fed1d83e22`; do not create duplicate
resources. The profile has one role, a 900-second session, and a session
policy limited to CreateSecret, DescribeSecret, and PutSecretValue on the
fixed secret ARN pattern. Its separate IAM role policy has the same actions
and scope. GetSecretValue, ListSecrets, DeleteSecret, other secrets and other
roles are denied. The role trust must accept only
`rolesanywhere.amazonaws.com`, the exact account-scoped ARN of this trust
anchor, and the broker certificate subject CN
`bakata-prod-dropi-credential-broker`; it must not retain direct assumption
from the SSM agent role. The profile is passed explicitly to the helper; the
profile API does not contain a trust-anchor association field.

## Cost

No AWS infrastructure or secret is added during identity bootstrap. IAM Roles
Anywhere has no additional charge in supported regions, and the CA is
self-managed on the existing host; AWS Private CA is not used. When the
administrator first saves the token, Secrets Manager will add one secret:
published US pricing is $0.40 per secret-month plus $0.05 per 10,000 API
requests (regional/tax pricing may vary). Status checks call DescribeSecret;
they do not read the secret value. See
[AWS Secrets Manager pricing](https://aws.amazon.com/secrets-manager/pricing/)
and [IAM Roles Anywhere](https://aws.amazon.com/about-aws/whats-new/2022/07/aws-identity-access-management-iam-roles-anywhere-workloads-outside-aws/).

The one-time CA key was intentionally not retained. Do not search for or
recover it. Bootstrap a new private CA on the production host with
`scripts/research_dropi_credential_pki.py bootstrap`. Before issuing, the
script verifies the existing `client.csr` signature, exact subject and
public-key match to `client.key`; never prints or exports the private key.
The new RSA-3072 CA key is root-owned, mode 0400, inside a mode-0700
root-only authority directory. Its self-signed CA certificate is valid for
365 days, CA:TRUE/pathlen:0, keyCertSign+CRLSign. The existing client key and
CSR are reused; the broker leaf is valid for 90 days, digitalSignature and
clientAuth, with the exact subject above. The new public CA certificate
replaces the source on the existing disabled trust anchor; no new anchor is
created. Never place either private key in GitHub, WordPress, Compose,
Secrets Manager or command output.

Install `bakata-credential-pki-renew.service` and its daily persistent timer.
The root-only service validates the CA, CSR/key pair, chain and client EKU,
and atomically renews the leaf when 30 days remain. It reuses the existing
client key/CSR and does not call Dropi or AWS. The credential-process provider
obtains fresh 900-second sessions; the broker SDK refreshes them without
permanent credentials or access to SSM agent credential files. The root CA is
not automatically rotated: the daily unit logs an expiry warning 60 days
before CA expiry; perform a controlled same-anchor CA rotation well before
expiry. Leaf certificates are capped so they cannot outlive the CA.

For emergency certificate revocation, first disable the profile and trust
anchor, then stop/disable the socket. This single-purpose anchor has only this
broker identity; disabling it prevents new sessions. Already issued STS
sessions may remain valid for up to 900 seconds. Recover by validating the
host, issuing a fresh leaf or new CA as appropriate, updating the same trust
anchor, re-verifying the role trust and runtime identity, then re-enabling
the profile/anchor/socket. Loss or compromise of the CA key requires a new
CA and same-anchor replacement; do not restore a private key from Git or
SSM. Never use a permanent IAM key or copy SSM credentials.

## Activation and rollback checklist

Keep the profile, trust anchor and socket disabled until all of these pass:

1. Save the previous IAM role trust document and public trust-anchor
   certificate outside Git as a rollback record; note that both AWS resources
   were disabled. Do not back up private keys in that record.
2. Verify the new CA and client cert locally on the host, verify their
   subjects/validity/permissions and use the official `aws_signing_helper`
   `credential-process` provider in `/etc/bakata/credential-broker/aws-config`.
   Use only the named `bakata-dropi-writer` profile and exact account/profile/
   role/trust-anchor ARNs; no static credentials, IMDS or SSM credential path.
3. Replace the trust-anchor source in place, set the exact Roles Anywhere
   role trust, then enable the anchor/profile only for the identity test.
   Verify `GetCallerIdentity` returns the exact account and assumed role;
   obtain a second temporary session to verify renewal. Disable both again
   immediately if any identity or permission differs.
4. Enable and persist the socket only after identity verification. Confirm
   peer UID 33, root:www-data 0660 socket permissions, startup identity check,
   successful metadata-only Secrets Manager request and denied Get/Delete/
   other-secret simulations.
5. Install/create the tmpfiles directory, apply the production overlay, and
   recreate only WordPress. Verify DB container ID/health, both volume names,
   WordPress health, read-only mounts, HTTPS redirect/login, and the effective
   PHP values. Exercise browser nonce/capability/password-field checks with
   synthetic input only. Never submit or request the real Dropi token.
6. Confirm the WordPress status response is `missing` for the absent secret;
   this proves the live metadata path and allows the empty password field.
   Do not create a placeholder secret or test a write. The first real
   CreateSecret/PutSecretValue must happen only when the administrator enters
   their actual token in WordPress.

If any step fails, leave or return the profile and anchor disabled, disable
the socket, stop only the broker if needed, and restore the previous IAM trust
document and anchor public certificate from the rollback record. Remove the
overlay and recreate only WordPress only if the PHP/container gate itself
must be rolled back; keep MariaDB and volumes untouched. Never report success
from simulation alone. Do not run a Dropi request or change catalog,
orders, inventory, payments, DNS or QA as part of this connection.
