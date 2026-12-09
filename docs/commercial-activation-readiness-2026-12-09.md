# Activación comercial: backup remoto y preparación para la primera venta (2026-12-09)

> **Registro histórico, no solicitud vigente de activación.** El único expediente
> operativo es [single-commercial-go-no-go-2026-12-09.md](single-commercial-go-no-go-2026-12-09.md).
> La evidencia de un punto de backup no implica continuidad operativa; no usar
> la matriz histórica siguiente como aprobación de PROD.

Estado: **backup remoto recuperable VERIFICADO**; **primera venta real NO-GO**
por gates técnicos y comerciales pendientes. No se desplegó ni se cobró nada.
PROD y TEST no se modificaron fuera de las operaciones de respaldo descritas.

## 1. Backup remoto S3: evidencia

Bucket `bakata-prod-candidate-backups-765761474007-us-east-1`
(cuenta 765761474007, us-east-1), versionado habilitado, cifrado por defecto
AES256, propiedad BucketOwnerEnforced, bloqueo público completo, denegación
de transporte no TLS y política que exige `If-None-Match: *` y AES256
explícito en `rehearsals/`.

Punto publicado desde PROD (`backup-20261209T130701Z`, prefijo
`rehearsals/backup-20261209T130701Z/attempt-01/`) mediante PUT condicional,
checksum SHA-256 y SSE-S3, con journal durable y pin root 0600:

| Objeto | VersionId | Bytes | SHA-256 |
|---|---|---|---|
| `database.sql.gz` | `mmzRpuWXgoSq6T0v3lWPeYCi7tIaVcyE` | 182798 | `3487d845bd178c7929be642fb860a50b1bbcc4cb38451a3342567bb04bca3d8c` |
| `wordpress.tar.gz` | `NGvOQ7zWf49Kg8.C6qWEIwjh2ogSEKFx` | 52151612 | `5aca323dc56af2c4fa6ff0dc74ab330cd5ccad7419570a9c574329dcedfca5ad` |
| `receipt.json` | `EfxsclHzDITkbdgJwS4zt0aqPe_vA24M` | 455 | `4d111ba66acce8f23c7a1fc8d2589ee9e1fce473e280e0153f03d7df6e878a84` |
| `restore-drill-receipt.json` | `alLhTQRhrtunsDSsbBnu4_axi5.6reH0` | 355 | `bad793fcbed98cbee4a3455f20b84804b1a9b0d57c573089ae903fc2bdc1b836` |
| `remote-receipt.json` | `YUYgGBQPOXP_i2fdUtmDgv.oBculssxa` | 911 | `c71ba8fbf5468353678d353fa1760374fca73a8629dad4b51e6b4557dcf50294` |

El pin local (SHA-256 `9039f86c0d7dc3f7f54735bc8e2f8efea1a28b56f288e102f0436cf5d7f51541`)
liga la versión y hash del recibo remoto; el recibo descargado coincide con
ese hash y con los VersionId anteriores. El recibo remoto declara
`runtime_digest 80a3c10a5b5dcb4a9a83b55a69d8d766e05e41496e70a923a7ee9e1d92ab73bc`
y `source_commit ee6bccce…`.

### Identidades y permisos mínimos

- Publicador: `BakataCandidateBackupPublisher`, trust solo al rol SSM y sesión
  exacta del nodo `mi-071156ed6317fad48`; política temporal con `s3:PutObject`
  únicamente en el prefijo exacto, condiciones de cuenta, `If-None-Match: *`
  y AES256.
- Restaurador: `BakataCandidateBackupRestore`, trust igual; política temporal
  con `s3:GetObjectVersion` por objeto y VersionId exactos y vencimiento
  `2026-12-10T23:59:59Z`.
- SDK en PROD: venv `/root/bakata-install/venv-remote` con
  `boto3==1.44.12`, `botocore==1.44.12`, `s3transfer==0.19.3`, instalados con
  hashes del lockfile desde PyPI; se instaló `python3.12-venv`. El SDK del
  sistema (1.34.46) no admite `IfNoneMatch` y no se usó para publicar.
  El venv usa `--system-site-packages`; esto no certifica un lock completo
  reproducible de todas las dependencias transitivas.
- **Revocadas** ambas políticas temporales al terminar la restauración;
  readback: solo quedan `SyntheticBackupPublicationOnly` y
  `SyntheticBackupRestoreVersionOnly`. No se crearon usuarios ni claves.

### Restauración efectiva

SSM `c87ece13-973d-47ab-9874-d41b1ce46a48`, Success/0, desde las versiones
exactas descargadas de S3 y verificadas contra el recibo: MariaDB desechable
con `--network none`, archivos extraídos por el drill revisado y validados.

```json
{"status": "isolated-database-and-files-restored", "network": "none",
 "restored_file_count": 10100, "restored_table_count": 72,
 "external_binds_verified": false, "deployment_authorized": false}
```

No se sobrescribieron datos activos. Los binds externos de la release no
están en el backup y su recuperación sigue pendiente de fuentes independientes.

### RPO, RTO, retención y costo

- **RPO propuesto: 24 h**, sujeto a implementación y medición, no garantizado.
  El único punto verificado es manual; no hay timer. Un RPO menor exigiría
  binlogs/WAL continuos, que la infraestructura actual no tiene.
- **RTO objetivo: 2 h** con operador y permisos preparados (decisión 15 min,
  identidad/permisos 15 min, descarga 52 MB ~1 min, importación 10–20 min,
  verificación 15 min, HTTPS y salud 10 min). Sin automatización es un RTO
  manual no garantizado; la restauración aislada de esta sesión terminó dentro
  del timeout del comando SSM. Los binds añaden tiempo si cambia la release.
- **Retención propuesta:** 30 días diarios (≈1,57 GB-mes, unos US$0,04/mes a
  US$0,023/GB-mes más solicitudes) sin expiración automática hasta que el
  operador apruebe RPO/RTO. No se añadió lifecycle de expiración ni se borró
  ningún punto. Los objetos son de claves distintas por fecha, así que el
  versionado no duplica el mismo punto; las versiones noncurrent sí deben
  revisarse antes de definir borrado.
- **Control de costos:** sin nuevos recursos AWS de pago. El presupuesto es
  trivial; una alarma CloudWatch o métrica de solicitudes sería un costo
  recurrente nuevo y requiere aprobación. Verificación mensual por listado
  de tamaños y umbral acordado.

### Automatización recurrente (preparada, no habilitada)

Las primitivas actuales fijan un único backup (`PREFIX`, hash del recibo y del
restore local). Para recurrencia se requiere parametrizar el identificador y
los recibos por punto, y un timer systemd en PROD que: cree el backup bajo el
lock compartido, publique en un prefijo fechado con las mismas condiciones,
registre el pin y un estado agregado, y no reintente resultados inciertos.
Debe haber **un solo runner** (no duplicar WP-Cron y Action Scheduler) y no se
borra ni expira nada sin aprobación. Esto es una propuesta de implementación
pendiente, no una capacidad activa. No se instaló timer.

### Visibilidad desde Control Bakatá (traspaso al Agente 1)

Contrato propuesto, solo agregados y sin secretos: `backup-status.json` con
`schema`, `last_success_utc`, `backup_id`, `remote_receipt_sha256`,
`pin_sha256`, `restore_verified`, `objects`, `bytes`, `error_code` y
`synthetic`. Control puede leerlo desde el host observer y mostrarlo en el
portal. Implementación preparada: `scripts/backup_status.py` (lectura
estricta de pin/journal, escritura atómica 0600, sin VersionId ni
credenciales) con `scripts/test_bci_backup_status.py`. No se modificó código
de Control ni se creó el archivo en PROD; la integración corresponde a su
propietario.

## 2. Clasificación de cron (PROD, solo lectura)

`DISABLE_WP_CRON=yes`. Inventario de hooks WP-Cron (todos vencidos salvo dos
futuros) y estados de Action Scheduler:

- **Mantenimiento/limpieza mutante sin despacho directo:** `wp_privacy_delete_old_export_files`,
  `delete_expired_transients`, `wp_scheduled_delete`,
  `wp_scheduled_auto_draft_delete`, `recovery_mode_clean_expired_keys`,
  `wp_privacy_personal_data_cleanup_requests`, `jetpack_clean_nonces`,
  `bakata_analytics_retention`, `bakata_bcc_retention`.
- **Mutante o con efectos comerciales, requiere revisión:** `action_scheduler_run_queue`
  (ejecuta toda la cola), `woocommerce_cancel_unpaid_orders` (cancela pedidos
  impagos), `woocommerce_scheduled_sales` (puede cambiar precios),
  `woocommerce_cleanup_sessions` (borra sesiones), `bakata_bcc_health`
  (posibles alertas), `bakata_bcc_intelligence_projection` (escribe
  proyección), `wc_admin_process_orders_milestone`,
  `wc_admin_unsnooze_admin_notes`, `wp_update_user_counts`.
- **Red/actualizaciones, fallará con HTTP bloqueado:** `wp_version_check`,
  `wp_update_plugins`, `wp_update_themes`,
  `woocommerce_marketplace_cron_fetch_promotions`, `jetpack_v2_heartbeat`.
- **Action Scheduler:** 251 acciones históricas `complete` de cancelación de
  impagos y mantenimiento WooCommerce; pendientes solo hooks de
  mantenimiento (cleanup, geoip, contadores, scheduled sales). No hay
  despachos de proveedor pendientes en esta foto.
- **Concurrencia por revisar:** WP-Cron puede disparar Action Scheduler y sus
  acciones no son por sí mismas un runner duplicado. Inventariar disparadores
  efectivos y verificar claims/leases antes de concluir duplicidad. Definir un
  runner operativo controlado sin desactivar protecciones nativas.
- **Recomendación:** mantener todo detenido hasta abrir comercio; entonces
  ejecutar hooks individuales seguros, clasificar de nuevo la cola y habilitar
  un solo runner. No ejecutar el backlog completo ni `woocommerce_cancel_unpaid_orders`
  o `scheduled_sales` a ciegas.

## 3. Mercado Pago sandbox

- PROD tiene `woocommerce-mercadopago` 8.11.0 activo pero **sin gateway
  habilitado** y `WP_HTTP_BLOCK_EXTERNAL=true`.
- **Identidad sandbox válida no verificada.** La afirmación anterior de ausencia
  de claves era incorrecta: consultaba opciones de gateway, no las globales.
  Se observó presencia de `_mp_public_key_prod/test` y `_mp_access_token_prod/test`,
  sin exportar valores ni certificar validez. Los gateways aparecían apagados;
  contratos offline y fallos inyectados no certifican aprobación/rechazo,
  webhook, firma, retry ni conciliación reales.
- Dependencia externa: acceso/inyección en sandbox por canal de secretos
  aprobado a identidades válidas existentes, y egress restringido revisado;
  no crear/reemplazar claves de PROD ni pedirlas en chat.
  Después: crear preferencia sandbox, pagar con tarjeta de prueba, verificar
  webhook firmado y estados, repetir evento, forzar rechazo y timeout,
  comprobar conciliación y reembolso. No se cobró nada real.

## 4. Dropify comercial en sandbox

- PROD ejecuta `wc-dropi-integration` 4.7.3 activo; el candidato comercial
  revisado es SHA-256 `13d36e4e004cf612418b4203547ea43cf9a3333f1bd15d54ef05681a0e8342e5`
  (53 archivos, árbol `2f4c5df05a2ab10de8fdc021623e9bfba513f7b8b38d82719dc7eeaeb4a157f6`).
- El workflow aislado `dropify-catalog-validation` ya ejercita activación y
  CRUD sintético de borrador en WordPress/WooCommerce desechables, con el
  proveedor simulado. Se conserva como validación existente; no se instaló en
  PROD.
- La importación real de productos, inventario y preparación de pedidos
  requiere credenciales sandbox de Dropi y red autorizada; además hay
  hallazgos abiertos de token/metadata, SYNC sobre productos existentes,
  imágenes por `file_get_contents` y autosync no cubierto por el guard.
  Dependencia de proveedor/operador documentada; no se despachó ningún pedido.

## 5. Auditoría legal y comercial (propuestas para aprobación)

No es asesoría jurídica ni aceptación. Requiere revisión del propietario y
abogado colombiano:

- **Consumidor (Ley 1480 de 2011):** información veraz y completa,
  precio en COP con impuestos, garantía legal, derecho de retracto en ventas
  a distancia (5 días hábiles), reversión del pago, atención de PQRS y
  responsabilidad del vendedor aunque use proveedor/dropshipping.
- **Datos personales (Ley 1581 de 2012, Decreto 1377 de 2013):** aviso y
  política de privacidad, autorización previa y granular, derechos del
  titular, canales de atención, medidas de seguridad, registro RNBD ante la
  SIC cuando corresponda y retención definida.
- **Comercio electrónico y prueba:** términos y condiciones con identidad del
  vendedor, NIT, domicilio, medios de pago, tiempos y costos de envío,
  cambios/devoluciones, garantía, retracto y privacidad; constancia de
  aceptación del checkout.
- **Tributario/facturación (DIAN):** determinar obligaciones aplicables de
  RUT, régimen, IVA y facturación con asesoría competente; cuando corresponda,
  verificar numeración/resolución y operación de factura electrónica.
- **Operación:** contrato con transportadora, cobertura, seguros por pérdida,
  política de pedidos duplicados/contracargo y quién asume reembolsos.
- Propuesta de textos y flujos: publicar páginas de términos, privacidad,
  retracto/devoluciones y garantía **aprobadas** antes de habilitar checkout;
  no generar textos legales automáticamente.

## 6. Adaptador de despliegue y candidato final

- Foto posterior independiente: release por binds concretos
  `ee6bccce…-80a3c10a…`, sin `current`/marcador de consumo; wrapper y directorio
  `/var/lib/bakata/production` sí existen. El ejecutor leído era anterior al
  latch. El binding en Git sigue bloqueado; readback nuevo requiere renovar
  SSO. Ver fechas/CommandIds en el expediente único.
- Hallazgo para el Agente 1: el ejecutor `scripts/bakata_prod_release_executor.py`
  cambia `/srv/bakata/current`, pero los contenedores activos montan la release
  por bind read-only desde `/srv/bakata/releases/…`; el puntero por sí solo no
  rewira el runtime en ejecución. La integración debe acordar si el despliegue
  recrea contenedores desde el puntero, con rollback completo probado. El
  directorio de producción existe en la foto posterior; no confundirlo con
  paquete actualizado, journal válido o aceptación de activación.
- Candidato de código: `feat/commercial-activation-readiness` sobre
  `origin/main` `6dc3c6d`, con Full CI y PR propios; los artefactos comerciales
  existentes (#339/#344) ya están en main. La instalación de Dropify y el
  despliegue requieren la transacción y la ventana autorizadas.

## 7. Matriz GO/NO-GO

| Área | Estado | Evidencia | Bloqueo / dueño |
|---|---|---|---|
| Backup remoto | **GO** | 5 objetos versionados, recibo ligado a pin | Retención y recurrencia: operador |
| Restauración remota aislada | **GO** | 72 tablas, 10100 archivos, network none | Binds externos: fuentes independientes |
| Permisos temporales | **GO** | Políticas aplicadas, usadas y revocadas | — |
| Recurrencia/alertas | **NO-GO** | Sin timer ni estado en Control | Implementación + Agente 1 |
| Mercado Pago sandbox | **NO-GO** | Gateways apagados; identidad/flujo real no verificados | Acceso sandbox seguro/proveedor |
| Conectividad comercial | **NO-GO** | HTTP externo bloqueado | Autorización técnica |
| Dropify comercial profundo | **NO-GO** | Candidato validado en CI aislado | Sandbox Dropi + revisión |
| Instalación Dropify en PROD | **NO-GO** | PROD con 4.7.3 activo | Transacción + ventana |
| Cron | **NO-GO** | Cola vencida, mutantes sin clasificar | Ventana + runner único |
| Adaptador de despliegue | **NO-GO** | Wrapper existe, integración operativa/current no demostrados | Agente 1; ventana requiere operador |
| Legal/privacidad | **NO-GO** | Textos pendientes de aprobación | Propietario/abogado |
| Productos reales | **NO-GO** | PROD: 0 productos publicados visibles, 0 zonas de envío; catálogo real pendiente | Agente 2/operador |
| Código/E2E/Full CI | **GO** | #339 y #344 en main; E2E aprobado | Mantener gates |

La primera venta real solo puede autorizarse cuando pasen pago sandbox,
conectividad, cron controlado, instalación Dropify reversible, respaldo
recuperable (ya verificado), textos legales y el adaptador de despliegue.
