# PROD: respaldo y restore remoto — NO-GO operativo

> **Histórico.** Producción vigente: [production.md](production.md). Este plan es para un servidor que ya no existe. Respaldo actual: `infra/prod4gb/README.md`.

Este es el runbook único para el intento
`rehearsals/backup-20261209T130701Z/attempt-01/`. **No ejecutar publicación,
lectura remota, cambios IAM ni restore en PROD** mientras el control de
seguridad anterior siga sin resolver y no haya autorización explícita,
ventana exclusiva, revisión de código y Full CI del SHA a ejecutar. La
aceptación del diseño no concede esos permisos. No tocar TEST.

## 1. Preflight y coordinación

1. Controlar un único operador y coordinar con agentes de Control e
   Intelligence la suspensión de cambios sobre PROD/IAM/red/Docker/DB.
   Registrar apertura/cierre y confirmaciones. Verificar STS cuenta
   `765761474007`, región `us-east-1`, Lightsail `bakata-prod-2gb` y SSM
   `mi-071156ed6317fad48` con los mecanismos aprobados. Detener ante
   identidad distinta, salud degradada o concurrencia.
2. Fijar SHA de código y Full CI exitoso para ese SHA; verificar sus bytes
   y SDK con hashes antes de cualquier instalación. En laboratorio, con el
   entorno Python previamente creado desde el lockfile revisado:

   ```sh
   python3 -m unittest discover -s scripts -p 'test_bci_candidate_remote*.py' -v
   python3 -c 'import boto3,botocore; print(boto3.__version__,botocore.__version__)'
   ```

   El lockfile `infra/research-aws/coordinator-requirements.lock` fija
   boto3/botocore 1.44.12 y sus hashes; instalar solo en un entorno aprobado
   con `pip install --require-hashes --no-deps -r <lockfile>`. La versión
   histórica del host 1.34.46 no admite `IfNoneMatch`. No desactivar TLS,
   verificación de certificados, checksum o condicionalidad.
3. Examinar capacidad de disco/RAM, DB/WP, Nginx/HTTPS y que el lock
   `/run/lock/bakata-candidate-ops.lock` sea el inode existente root:root
   0600; no eliminarlo ni reemplazarlo. Detener si existe
   `/var/lib/bakata/production/installation-in-progress` o journal incierto.
4. Confirmar vigencia/RPO del punto `backup-20261209T130701Z`; no asumir que
   incluye escrituras posteriores. Su recibo SHA-256 es
   `4d111ba66acce8f23c7a1fc8d2589ee9e1fce473e280e0153f03d7df6e878a84`;
   el restore local aislado tuvo recibo
   `bad793fcbed98cbee4a3455f20b84804b1a9b0d57c573089ae903fc2bdc1b836`.
   SSM de ensayo `27cfc68d-7ddc-4457-8fad-e615ce05a2e4`; verificación
   `30f1fe3c-8284-43cc-b1be-99bb1ac47605`. No repetirlo sin motivo.
5. Confirmar retención, presupuesto y disponibilidad de fuentes de binds.
   El backup contiene datos y configuración sensibles y **no** contiene los
   bytes de los binds inmutables. No imprimir contenido, tokens ni SQL.

## 2. Control bloqueante y permisos propuestos

La primera evidencia del bloqueo está en commit `27c3e13`; no conserva ID,
texto, herramienta ni regla. El SSM `908e3667-3f3d-4569-8895-83444c911748`
fue una inspección SDK exitosa, no el evento de denegación. El operador debe
obtener del administrador del entorno el enlace/ID del evento original,
nombre de herramienta, regla y mensaje saneado, y la decisión de aprobación
con alcance y vencimiento. Sin esa resolución **NO-GO**. No cambiar canal,
identidad, endpoint o política para eludir el control.

Tras resolución y autorización separada, el cambio exacto propuesto está en
[PR #327, comentario 7553225148](https://github.com/donardi-1997/bakata/pull/327#issuecomment-7553225148):

- `BakataProdSSMRole`: política inline temporal adicional, solo
  `sts:AssumeRole` sobre `BakataCandidateBackupPublisher` y
  `BakataCandidateBackupRestore`, con vencimiento acordado. No modificar
  trust; conservar el vínculo a la sesión SSM exacta.
- Publisher: `s3:PutObject` solo sobre cinco claves literales bajo el prefijo
  anterior: `database.sql.gz`, `wordpress.tar.gz`, `receipt.json`,
  `restore-drill-receipt.json`, `remote-receipt.json`. Exigir cuenta,
  `If-None-Match: *`, AES256 y vencimiento; sin Get/List/Delete.
- Restore: tras conocer versiones, `s3:GetObjectVersion` por cada clave
  literal y su `s3:VersionId` exacto, cuenta y vencimiento; sin lectura de
  versión actual, List/Put/Delete. Los roles sintéticos existentes no
  autorizan backup real; el plazo del permiso sintético de lectura venció.
- No cambiar la política del bucket, desactivar versionado/cifrado ni
  agregar multipart. El checksum se verifica por cliente y respuesta; no
  afirmar que la política actual exige SHA-256.

Antes de aplicar: guardar readback, revisar y simular permisos positivos y
negativos, tiempo de expiración y quién hace cada cambio. Rollback: retirar
**solo** las políticas inline temporales añadidas y comparar readback con
el baseline; nunca borrar versiones ni alterar permisos ajenos. Sesiones ya
emitidas pueden durar hasta su vencimiento.

## 3. Publicación y custodia

`scripts/candidate_remote_s3.py` fija bucket, cuenta, claves y punto local.
Sus clientes S3 y STS deben proceder de la misma sesión de credenciales
temporales del rol dedicado, con región y TLS verificados, SDK compatible y
un único intento; no copiar credenciales de SSM ni usar claves permanentes.
Los wrappers no crean roles ni credenciales. La integración del operador con
el mecanismo autorizado de credenciales **no está todavía validada** y no
existe CLI de producción lista para ejecutarse.

Después de cerrar esa brecha y superar los gates, la entrada revisada
`publish_from_local(client, sts)` exige root/host exacto, lock, archivos y
hashes esperados; crea journal exclusivo root 0600 con fsync. Publica cuatro
objetos y por último el recibo remoto, con VersionId no nulo y checksum
verificados. No volver a ejecutar si existe journal o pin. Error, timeout,
checksum ausente o resultado parcial = **incierto**: detener, conservar
journal y reconciliar manualmente las claves/versiones exactas mediante
identidad de lectura aprobada. No repetir PUT ni generar recibo final por
convención.

El pin se escribe root 0600 con fsync y se obtiene su SHA-256. El operador
debe custodiar **independientemente del host y del objeto S3** el SHA del pin,
VersionId/hash/tamaño del recibo y el journal, por un canal aprobado y sin
datos personales. Verificar que puede recuperarlos antes de aceptar el
punto. El archivo local por sí solo no es custodia independiente. Si falló
la escritura del pin, preservar journal y reconciliar; no reiniciar.

## 4. Restore aislado y binds

Solo tras autorización y permisos exactos por versión, el wrapper
`restore_from_s3(client, sts, pin_directory, expected_pin_sha)` comprueba el
hash independiente del pin, descarga VersionId exactos y valida bytes,
checksum y SSE. El restaurador usa el lock y journal propios; MariaDB
desechable corre con `--network none`, los archivos se extraen con el
validador de #327 y **no** se arranca WordPress ni credenciales históricas.
Registrar conteos, hashes, limpieza de recursos y salud de PROD. No declarar
éxito por descarga o checksum sin importación DB y extracción completas.

Para binds, obtener de fuentes separadas y autorizadas el BPR, manifest
auxiliar y tres fonts; comprobar sus hashes fijados. La función
`candidate_remote_bind_recovery.recover(root, artifact, assets)` reconstruye
en un directorio privado nuevo y verifica el runtime compuesto
`80a3c10a5b5dcb4a9a83b55a69d8d766e05e41496e70a923a7ee9e1d92ab73bc`,
sin activar ni sobrescribir mounts. La prueba sintética no demuestra que
esas fuentes reales existan fuera de PROD. Un restore integral exige probar
su recuperación real y preservar la cadena de procedencia separadamente.

## 5. Cierre y criterios de NO-GO

Registrar SHA/Full CI, operador y ventana, identidades sin secretos,
objetos/VersionId/checksums, hash y custodia del pin, recibos de restore,
digest de binds, recursos y limpieza, salud posterior y readback IAM tras
rollback. Ante duda, fallo de limpieza, pérdida de pin o escrituras
concurrentes: NO-GO, conservar evidencia y escalar; no borrar objetos ni
restaurar sobre DB activa.

El tamaño observado de SQL+WP es 52.334.410 bytes (~0,052335 GB decimales);
30 copias retenidas un mes son ~1,57 GB-mes sin binds, solicitudes ni
transferencias. Aplicar tarifa regional vigente y presupuesto aprobados;
no existe autorización para expiración automática o borrado. Un backup
versionado no es WORM ni prueba de recuperación comercial.

## Revisión de seguridad del código

Revisión interna del autor: S3 y STS deben compartir el mismo proveedor de
credenciales para impedir validar un rol y usar otro cliente; la prueba SDK
verifica rechazo de sesiones distintas. El marcador de instalación se
comprueba de nuevo **dentro** del lock tanto en publicación como en restore.
Versiones ausentes, `null`, checksum/cifrado incorrectos, SDK sin
condicionalidad, lectura de pin alterada, symlinks y reintentos se rechazan.
Estas comprobaciones no sustituyen una revisión independiente, ni prueban
IAM/SCP, disponibilidad de fuentes de binds, aislamiento real de Docker,
operación de credenciales o custodia externa. El código es NO-GO operativo
hasta que el operador revise esas puertas y autorice el flujo completo.
