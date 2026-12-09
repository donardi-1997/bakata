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

No se han creado roles de publicación/restauración ni habilitado timers.
La recuperación remota permanece pendiente y el cutover sigue NO-GO.
