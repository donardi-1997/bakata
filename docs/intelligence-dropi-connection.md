# Intelligence — configuración de conexión Dropi

## Experiencia del administrador

Intelligence → Conexión Dropi. En HTTPS, con el broker privado instalado,
introducir nombre de tienda (p. ej. bakata.store) y token de integración en el campo password. El lector asigna internamente el ID local 1, nunca el ID de una tienda comercial; el token selecciona la cuenta del proveedor.
Guardar usa POST, capability manage_options, nonce y redirección 303. El token
no se almacena en opciones/transients, no se vuelve a renderizar, no se devuelve
en respuestas y no se transmite a Dropi. Solo se guarda el nombre no secreto de
tienda y un estado transitorio por administrador. El formulario permanece
deshabilitado sin HTTPS o socket accesible. No copiar tokens de Dropify.

Comprobar configuración consulta DescribeSecret (sin GetSecretValue) y confirma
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
socket, and a successful metadata-only check (configured or missing).
A listening socket alone cannot enable token input. No provider call is
made by the gate. Replacement confirmation appears only for an existing
credential. The configured store name may be changed only before creating
the first credential.

Use the reviewed production-only overlay
`infra/research-worker/compose.credential-broker.yaml` with the existing
production Compose file, never on QA or CI. Install the reviewed PHP INI
file at /etc/bakata/credential-broker/wordpress-credential-security.ini
(root-owned, read-only) and the tmpfiles rule in /etc/tmpfiles.d/ before
mounting the directory. Persist the overlay in the production deployment
procedure (Compose must include both files each time WordPress is recreated).
Recreate only WordPress after comparing the rendered configuration with
the existing container, preserving DB, volume, image, ports and all other
settings. Verify web health and effective WordPress PHP settings afterward.
Do not expose a socket until the broker's dedicated identity is operational.

The writer role exists in AWS and its exact secret scope was simulated.
A connector security control blocked the prior effective temporary session
probe. Do not bypass the restriction, copy the host SSM credential file
into the container or grant a long-lived AWS key. The supported broker
credential provider and effective session must be established by an
authorized execution environment before enabling the socket. No secret
creation until the operator submits their actual credential.

The updated service requires a reviewed non-secret AWS configuration file
at /etc/bakata/credential-broker/aws-config and the named profile
bakata-dropi-writer. It disables IMDS, ambient key variables and the normal
shared-credentials path. The profile must obtain short-lived credentials
through an approved provider, not static keys or direct access to the SSM
agent's source credentials. On startup the broker verifies GetCallerIdentity
against the exact account and assumed role BakataIntelligenceDropiCredentialWriter
before accepting socket requests. Keep the unit/socket disabled until the
profile exists and is verified. The IAM policy simulation does not prove
the actual runtime session.
