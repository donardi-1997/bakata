# Backups remotos de la candidata

Estado: infraestructura S3 creada y comprobada; **ningún backup de aplicación
publicado todavía**. El binding observado está en
`infra/ops-control/candidate-backup-storage.json`. No es una plantilla para
crear otro bucket ni autoriza una restauración comercial.

## Infraestructura verificada

Bucket exclusivo en us-east-1, cuenta 765761474007, versionado Enabled,
SSE-S3 AES256, propiedad BucketOwnerEnforced, bloqueo público completo y
política que deniega transporte no TLS. Lifecycle aborta multipart incompleto
a siete días; no expira objetos completados ni versiones. No se habilitó
Object Lock; versionado no equivale a inmutabilidad WORM.

Prueba sintética: PutObject condicional If-None-Match *, checksum SHA-256,
AES256 y versión no nula; HEAD de esa versión confirmó checksum y 104 bytes.
No incluye archivos, secretos ni datos de la aplicación. No acredita el
publicador del host ni la recuperación remota de un respaldo real.

## Contrato pendiente de implementación

- Publicar solo un backup aislado con recibo de creación y restore local
  verificado, bajo prefijo exclusivo rehearsals/. Nunca usar el bucket Dev
  ni los buckets de evidencia Control.
- Tratar el dump y archivo WordPress como datos confidenciales: el archivo
  contiene wp-config.php. La restauración debe distinguir configuración
  histórica y configuración nueva; nunca activar credenciales heredadas.
  Revisar la protección de los datos y el alcance exacto antes de transferir.
- Identidad de publicación temporal y dedicada, solo PutObject para los
  nombres permitidos; sin lectura, enumeración, eliminación o cambio de
  configuración del bucket. Identidad de restauración separada, con
  GetObjectVersion limitado a versiones específicas y expiración de acceso.
- Escrituras condicionales If-None-Match * y SHA-256 de cada objeto;
  validar VersionId y checksum del servidor. Exigir condicionalidad mediante
  política revisada, no solo por convención del cliente. Ver
  https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes-enforce.html.
  El recibo remoto debe publicarse al final, ligar backup, restore local,
  inventario de objetos y VersionId/checksum, y nunca afirmar éxito parcial.
- Probar primero con fixtures sintéticos, incluyendo rechazo de otro bucket,
  escritura repetida, falta de cifrado/checksum, recibo ausente y permisos de
  lectura/eliminación. Después descargar únicamente versiones registradas,
  verificar bytes y repetir restore aislado de datos. No encender comercio.
- Definir retención, RPO/RTO y presupuesto antes de habilitar recurrencia;
  no eliminar puntos de recuperación existentes por esta tarea.

## Reconciliación IAM y protección de escritura

Se creó el rol `BakataCandidateBackupPublisher`, limitado a PutObject de
`validation/publisher-contract-v1.json` con If-None-Match * y AES256
explícitos. El rol `BakataCandidateBackupRestore` solo permite
GetObjectVersion de la prueba sintética original, con versión exacta
`pm0oeCaUdVmOCGttjZ5Jmy6.wqBk9OS_` y expiración de autorización
2026-12-09T03:33:03Z. Ambos trusts se limitaron al rol SSM y sesión del
nodo candidato exacto, sin modificar la política del rol SSM.
Readback de trust y políticas inline coincide con los documentos aplicados.
No tienen alcance para respaldos de aplicación.

La política del bucket conserva la denegación de transporte no TLS y
deniega PutObject sin If-None-Match * o SSE AES256 explícito bajo
rehearsals/ y en la clave de prueba del publicador. Se verificó readback.
Se admite inicialmente solo PutObject individual, no multipart; no se
exime la iniciación multipart de las condiciones.

SSM `908e3667-3f3d-4569-8895-83444c911748` Success/0 verificó
boto3/botocore 1.34.46 y ausencia de IfNoneMatch en PutObject del SDK
instalado. Requiere dependencia compatible revisada, sin retirar la
protección S3. La posterior prueba remota de identidad y lectura
sintética fue bloqueada por controles de seguridad de la herramienta.
No se declara probada la asunción de roles ni la escritura/lectura con
ellos. No se buscará una vía alternativa al bloqueo.

No se ha implementado el publicador de aplicación ni habilitado timers.
No se han transferido archivos reales. La recuperación remota permanece
pendiente y el cutover sigue NO-GO.

## 2026-12-09 — Punto previo a sustitución comercial

Main d4734c615b52a044d818ffcafe86f285c05b0ff7. Preflight SSM
2f5f728a-8472-44bb-8c5c-c7ae7e981f75 confirmó scripts exactos, runtime
activo y 50 GB libres. Primer backup 2aac4a3a-d71b-4165-8985-4f2893921b73
bloqueado por ValueError. Diagnóstico 06c39e53-0bfe-408b-83d5-8c76f49dcaba
confirmó lock root:root 0644, volumen y schema correctos. Se reparó el
mismo inode bajo flock exclusivo a 0600, sin eliminar ni reemplazar
el lock. Se propone tmpfiles para prevenir recurrencia tras reinicio;
no instalado todavía.

Backup 9dee18a5-22d6-4bac-88a5-f61826738d14 Success/0:
backup-20261209T130701Z, receipt SHA256
4d111ba66acce8f23c7a1fc8d2589ee9e1fce473e280e0153f03d7df6e878a84.
WP/DB y endpoints públicos sanos después de la parada del escritor.
Restore bad0143e-2e1e-49d7-bbf6-553d1a6ea66f Failed/2 BrokenPipeError.
Diagnóstico cc7f5a1e-f334-447c-b3ed-422500227705 Success/0:
ambos hashes exactos; SQL gzip completo 1301876 bytes descomprimidos,
archivo SQL comprimido 182798 bytes, archivo WP 52151612 bytes.
Contenedor descartable eliminado, sin evento OOM observado; ping retornó
0 y la importación inmediatamente retornó 1. No se pudo establecer
causa definitiva porque el stderr SQL no se conserva. Hipótesis:
ping prematuro del daemon de inicialización o autenticación no válida.
Se propone esperar PID1 mariadbd, healthcheck InnoDB y SELECT 1 autenticado,
con test unitario. Repetir restore solo después de validar SHA exacto.
No declarar restore exitoso hasta recibo nuevo; no instalar Dropify.
El recibo de backup liga el release histórico montado, no el HEAD de main;
el backup no incluye los bytes de los bind mounts externos como snapshot
integral del host. No se transfirieron archivos ni modificó IAM, S3 o TEST.
La prueba remota de identidad anteriormente bloqueada sigue sin reintento.
