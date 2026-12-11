# Backups remotos de la candidata

> **Actualización 2026-12-09:** el backup de aplicación
> `backup-20261209T130701Z` fue publicado en S3 con permisos mínimos
> temporales y restaurado aisladamente (72 tablas, 10100 archivos, red
> `none`). Las identidades temporales ya fueron revocadas. Evidencia
> completa, RPO/RTO y matriz GO/NO-GO en
> [`commercial-activation-readiness-2026-12-09.md`](commercial-activation-readiness-2026-12-09.md).
> Las secciones siguientes describen el contrato previo y su historia.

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

## Restore local verificado — 2026-12-09

Tras ventana exclusiva coordinada con ambos agentes, SSM
`27cfc68d-7ddc-4457-8fad-e615ce05a2e4` Success/0 instaló una copia
separada del drill revisado en `b5fc043`, SHA-256
`e890bf8839325f3d45e0b465f0251ff17384a3264862405791399756e692a65b`,
y lo ejecutó una vez sobre `backup-20261209T130701Z`. Con DB desechable
sin red restauró 72 tablas y 10100 archivos; recibo 0600 SHA-256
`bad793fcbed98cbee4a3455f20b84804b1a9b0d57c573089ae903fc2bdc1b836`.
SSM independiente `30f1fe3c-8284-43cc-b1be-99bb1ac47605` Success/0
confirmó limpieza, MariaDB activa lista, WP y DB activos, HTTPS inicio y
login 200 y lock root 0600. No prueba S3 ni incluye binds externos.

## Ensayo sintético de protocolo — no desplegable

`scripts/candidate_remote_backup_fixture.py` modela solo en memoria un
bucket ficticio: identidades de publicación/restore distintas, PUT
condicional, SHA-256, AES256, recibo final y lectura por versiones fijadas.
El verificador exige el hash y versión del recibo retenidos fuera del propio
objeto. Sus pruebas incluyen permisos negativos, fallo incierto, duplicados,
datos alterados y recibo ausente. El módulo rechaza cualquier transporte que
no sea su emulador en memoria: **no es cliente S3 ni publicador productivo**,
no asume identidades AWS y no restaura MariaDB. Su resultado afirma solamente
que bytes sintéticos versionados coinciden, nunca restore remoto real.

La ampliación IAM/S3 y la prueba real siguen bloqueadas hasta revisión y
autorización explícita del operador y resolución del control de seguridad.
Propuesta de recursos, claves, permisos temporales y rollback:
[comentario de coordinación](https://github.com/donardi-1997/bakata/pull/327#issuecomment-7553225148).
No modificar TEST ni reintentar o eludir el control bloqueante.

## Componentes S3 en preparación — NO listos para ejecución

`scripts/candidate_remote_s3.py` contiene primitivas para clientes boto3
separados: verificación de cuenta y rol STS, endpoint regional TLS,
un único intento, bucket y claves fijadas, PUT con `IfNoneMatch`, SSE-S3
y SHA-256, recibo final, GET por versión exacta y comparación de
VersionId/checksum/cifrado/bytes. Hay un journal exclusivo con fsync y una
función de reconciliación que lee una versión identificada sin reintentar.
El restore aislado reutiliza los extractores y MariaDB desechable de #327;
no arranca WP ni activa configuración histórica. La prueba SDK usa Stubber,
sin red ni datos reales.

Los wrappers propuestos leen solo el backup fijado con controles de archivo,
lock compartido y journal exclusivo; `restore_from_s3` descarga versiones
fijadas y llama al restore aislado. El pin se crea una sola vez, root 0600,
con fsync; la restauración exige su SHA-256 suministrado independientemente.
La custodia externa del hash es un **paso manual del operador**, no una
replicación externa automática ni prueba de autenticidad por sí sola.
Aún no tienen CLI ni manejo automatizado de credenciales o autorización.

**No es todavía un publicador/restaurador listo para operar**: faltan
prueba integrada de restore S3 con SDK/identidades reales, custodia externa
operativa del hash del pin y del journal en caso de caída,
separadas, límites de recursos, recuperación verificada de los binds,
revisión de seguridad y Full CI del SHA final. El callback de journal en la
primitiva de bajo nivel no garantiza que el llamador use `ExclusiveJournal`;
solo el wrapper previsto lo exige.
Un recibo de bytes no demuestra restore ni autenticidad independiente.
No ejecutar estas funciones con datos reales hasta cerrar esas brechas y
resolver el control de seguridad por el canal oficial.

El backup local observado contiene 52.334.410 bytes en SQL+WP, unos
0,052335 GB decimales por copia antes de recibos, versiones, binds y overhead.
Treinta copias iguales serían aproximadamente 1,57 GB-mes si cada una
permanece todo el mes, sin considerar solicitudes ni transferencia. Coste
estimado = GB-mes × tarifa regional vigente + solicitudes/transferencias;
no se ha consultado tarifa ni presupuesto. Retención recurrente, RPO/RTO y
borrado requieren decisión específica; no habilitar lifecycle de expiración
ni eliminar puntos existentes por esta propuesta.

Los binds no están en estos objetos. El manifest de runtime fijado
`80a3c10a5b5dcb4a9a83b55a69d8d766e05e41496e70a923a7ee9e1d92ab73bc`
depende de BPR `e7361c65693ba9567e7e0c6c729d8b52b81f3fa0d5c584c540369be74067b5af`
y assets `5e626be625991b35e6092e53788282e06eebc9420e23dacdabba13ebbd03c48b`.
`scripts/candidate_remote_bind_recovery.py` usa el verificador BPR existente
y el manifest compuesto para reconstruir en un directorio privado nuevo,
sin activar mounts ni reemplazar releases, y rechaza bytes, symlinks o
digests distintos. Pruebas con archivos sintéticos no prueban que las fuentes
reales estén disponibles fuera del host ni respaldadas en S3. Ningún restore
es completo hasta preservarlas y recuperar sus bytes reales por digest en
aislamiento.

En WSL se instaló `boto3`/`botocore` 1.44.12 con `--require-hashes
--no-deps` desde `infra/research-aws/coordinator-requirements.lock`.
Las pruebas conjuntas de transporte, wrappers POSIX y binds fueron 20/20
con datos sintéticos y Stubber; las funciones de restore DB se simularon,
sin Docker ni solicitudes AWS. No es evidencia de S3 ni de restore real.

**Intervención del operador sobre el bloqueo de herramienta:** localizar
el evento original de denegación en el registro administrativo del entorno
que ejecutó la prueba y aportar el identificador del evento, herramienta,
regla/permiso y alcance permitido, sin credenciales ni payload. El
administrador de ese entorno debe habilitar, si procede, la operación
específica mediante su flujo de aprobación normal y confirmar el alcance
y vigencia. El repositorio no identifica el producto, mensaje ni mecanismo
exacto del control, por lo que no es posible dar un comando de desbloqueo
seguro ni atribuirlo a IAM. No sustituir ese paso por otra herramienta,
identidad, endpoint o permiso AWS.

Revisión histórica: el commit `27c3e133965b7ce2e972402c9b444a3e3ca16082`
es la primera evidencia del bloqueo. Solo registra que ocurrió después del
SSM `908e3667-3f3d-4569-8895-83444c911748`, que fue una inspección SDK
exitosa, **no** el evento de denegación. Ni ese commit ni el PR #323
contienen ID, texto de denegación, nombre de herramienta o regla. El
operador debe aportar esos cuatro elementos o el enlace al evento original,
y la decisión de autorización/alcance/vencimiento del administrador del
control. No compartir tokens, cuerpos de petición ni datos del backup.
