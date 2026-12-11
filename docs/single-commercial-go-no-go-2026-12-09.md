# Solicitud única de ventana comercial — Bakatá PROD

**Decisión solicitada ahora: NO-GO para activar.** Este es el único expediente
operativo de ventana; sustituye propuestas parciales anteriores, no sus pruebas
históricas. No autoriza cambios, publicación, cobros, mensajes ni pedidos.
TEST queda fuera. Mantener `deploy_enabled=false` e Intelligence
`activation=false`; no crear marcadores para eludir gates.

## 1. Identidad, vigencia y bloqueos de evidencia

- Cuenta `765761474007`, región `us-east-1`, nodo `mi-071156ed6317fad48`,
  hostname `ip-172-26-0-229`.
- **Readback nuevo bloqueado** el 2026-12-09, comprobación local
  `20:37:42Z`: `Token has expired and refresh failed`. Los intentos SSM/S3
  fallaron antes de devolver CommandId o datos; no hubo operación remota.
- La última lectura independiente del runtime es SSM
  `65db19ab-3da5-42d0-8626-7364499d24df`, Success/0: WP/DB corriendo, binds
  core/tema concretos a `ee6bccce…-80a3c10a…`, red interna, `current` y marcador
  de consumo ausentes; wrapper y directorio de producción **sí** existen.
- Fuente del ejecutor instalada leída por SSM
  `255022ad-bce5-48c4-891c-79c863b686b3`, Success/0:
  SHA `e40a35e455f237120a574909115248ec5bbdda2140fcd7259615e043dd5e687a`.
  Era anterior al latch y solo cambiaba punteros. No presume estado actual.
- Wrapper leído por SSM `9bace6a1-e3ed-4a89-b2bd-12b960819048`,
  SHA `13a9f564372d42ac1095131eaccff110fbd6212c8d18f0d83a03a7acd9cb27c5`.

**No confundir código integrado con paquete instalado.** El binding en Git
sigue bloqueado; eso no demuestra flags efectivos de una API desplegada.
La orden de mantenerlos inactivos sigue vigente y requiere readback antes de GO.

## 2. SHAs y pruebas verificadas independientemente

Todos los runs siguientes fueron releídos por API como `workflow_dispatch`,
`success` para el SHA exacto; no son una aprobación universal de `main`.

| PR / alcance | SHA probado | Full CI |
|---|---|---|
| #369 backup-status corregido | `b00295efb7cdd3241ff1ff294bf75380ec6a5125` | `48383526592` |
| #373 shim admin acotado | `b54dca163882c731b046fd1879c6b3d7ab7eb1cf` | `48384219325` |
| #376 extensión runtime/rollback | `b33277e454942714eeb1d48ce4f35c32744a0f7e` | `48385744501` |
| #378 manifiesto compatible | `bc4b6700a79a759045366fde22a18a96fd7587cf` | `48387160640` |
| #383 migraciones y protección de deltas | `394dc3e233b4a0332e7564f88bf37452fa8eab2c` | `48391290612` |
| #389 generador MP en cuarentena | `4174778b6625a6f54f1968a2e818e5713c70eaf9` | `48394366868` |
| #392 staging MP y paquete | `72d8e83ea4ccd47454fb3b750eb4b2a96ae9c9fb` | `48396300878` |
| #396 prueba WP/Woo/DB unificada | `d8a67459860b09e1e53e63cd14d1d6d176acc07a` | `48399413861` |

#396 integrado: `9acad7a8635bac3036292fccd6aa45e278439801`, confirmado después
del evento de GitHub. El primer intento recibió 502 y luego informó merge en
progreso; no se asumió éxito hasta leer state=MERGED y mergeCommit.
No se usó `--admin`.

Pruebas pesadas adicionales, **opt-in y no ejecutadas automáticamente por ese
gate general**:

- Restore S3 histórico: 72 tablas, 10100 archivos, red none, binds externos no
  certificados. SSM `c87ece13-973d-47ab-9874-d41b1ce46a48`.
- WP DB `60717→61833`, Woo `11.2.0→11.3.1`, 9 callbacks reales, CPT→HPOS
  sync/verify. Clon restaurado pierde deltas; fuente los conserva (#383).
- MP PHP: admin oficial 500, candidato 200 con estado desconocido y sin
  cache de éxito ante timeout/DNS/TLS/bloqueo/429/500. Sin proveedor real (#389).
- WP/Woo/DB unificado: BPR de 154 archivos, cinco recreaciones WP,
  26 CLI, 921 archivos efectivos por consumidor; rollback y recuperación con
  latch, DB no restaurada/recreada, home/admin 200 (#396).

Referencias: `unified-composite-runtime-rehearsal-2026-12-09.md`,
`commercial-recovery-safety-2026-12-09.md`,
`composite-vendor-staging-2026-12-09.md`.

## 3. Candidato y parámetros aún no aprobados

| Campo requerido | Estado |
|---|---|
| SHA comercial final en main + Full CI exacto | **PENDIENTE**, no usar automáticamente ningún SHA anterior |
| BPR final + assets auxiliares auténticos | Pendiente; el ensayo usó auxiliar vacío y no certifica fonts históricos |
| Runtime compuesto final y baseline completo | Pendiente de artefactos finales y custodia A1 |
| MP candidato | ZIP `789cb8aa1ae8f83c331f965585aee4ce084e7485b02afdc3b6a7ce7fa5deddf0`, no instalado |
| Baseline MP oficial | ZIP `07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989` |
| Dropify definitivo | Selección y validación profunda pendientes; commercial-draft no equivale a integración real |
| Snapshot fresco remoto y pin independiente | Pendiente para la ventana y su runtime exacto |
| Paquete adaptador, document version SSM y hashes | Pendientes de readback/aceptación A1 |
| CorrelationId de Control | Pendiente, 64 hex; no regenerarlo al reintentar |
| Horario UTC, duración máxima, recuperación y responsables presentes | Pendientes tras cerrar gates técnicos |

Solo hay un manifiesto de código: `runtime-manifest.json`,
`bakata-composite-runtime-v1`. El contrato infraestructura tiene discriminador
distinto. Parámetros de solicitud, ledger y recibos no son otro manifiesto de
release. SHA BPR identifica first-party; digest compuesto identifica todos los
bytes, incluido vendor. Registrar procedencia del ZIP MP modificado.

## 4. Comandos revisados de lectura — ejecutables tras renovar SSO

En el equipo del operador, **solo reautenticación y consultas**:

```powershell
aws sso login
aws sts get-caller-identity --query '{Account:Account,Arn:Arn}' --output json
aws ssm describe-instance-information --region us-east-1 `
  --filters Key=InstanceIds,Values=mi-071156ed6317fad48 `
  --query 'InstanceInformationList[].{InstanceId:InstanceId,PingStatus:PingStatus}' --output json
```

No usar otro perfil/rol como bypass de la sesión vencida. El usuario no debe
pegar tokens ni credenciales en chat.

`scripts/commercial_go_readonly.py` es el payload revisado de preflight:
exige root/hostname fijo; AST y hashes sin ejecutar el ejecutor; `docker
inspect` con campos permitidos; SQL en transacción READ ONLY con ROLLBACK,
solo agregados de productos/configuración comercial/envíos/páginas legales.
No carga WP, no consulta pedidos por SQL, no imprime credenciales ni dumps.
El prefijo SQL `wp_` está fijado: si no coincide, falla y requiere revisión,
no descubre o consulta otros tenants a ciegas.

Enviar **solo ese contenido fijado al SHA revisado**, vía
`AWS-RunShellScript` al nodo anterior, después de comprobar cuenta/identidad.
Leer su CommandId con:

```powershell
aws ssm get-command-invocation --region us-east-1 `
  --command-id <COMMAND_ID_DE_LA_LECTURA> --instance-id mi-071156ed6317fad48
aws s3api get-bucket-versioning --region us-east-1 `
  --bucket bakata-prod-candidate-backups-765761474007-us-east-1
aws s3api get-bucket-encryption --region us-east-1 `
  --bucket bakata-prod-candidate-backups-765761474007-us-east-1
aws s3api get-bucket-lifecycle-configuration --region us-east-1 `
  --bucket bakata-prod-candidate-backups-765761474007-us-east-1
```

No ejecutar el wrapper “para ver qué hace”: es mutante si sus gates cambian.
No ejecutar WP-CLI para esta inspección, pues su bootstrap puede escribir.
Preservar salidas saneadas y timestamps, sin volcar opciones completas.

## 5. Comandos mutantes: NO autorizados, secuencia no ejecutable todavía

**No existe aún un conjunto completo aprobado para PROD.** El ejecutor de Git
sin `runtime_apply` conectado bloquea `runtime-adapter-required`; el instalado
histórico no contiene las correcciones. Copiar módulos y crear un marcador no
lo resuelve. A1 debe entregar el adaptador concreto y hashes, no habilitarlo
por declaración.

Única interfaz prevista de dispatch (ejemplo documental, **NO ejecutar**):

```text
aws ssm send-command --region us-east-1
  --document-name Bakata-Prod-Deploy
  --document-version <VERSION_REVISADA>
  --instance-ids mi-071156ed6317fad48
  --parameters file://<PARAMETROS_APROBADOS_POR_CONTROL.json>
```

Ese archivo solo contiene parámetros del contrato existente:
`Sha=["<40-hex-aprobado>"]`, `CorrelationId=["<64-hex-de-Control>"]`.
La versión del documento y su cuerpo deben estar fijados/verificados; no usar
`$LATEST`. No añadir command/path/env arbitrarios ni rutas de recuperación
improvisadas. No enviar el comando mientras quede un placeholder o gate abierto.

No hay CLI de rollback productivo completo aprobado: **no inventar `--rollback`
ni ejecutar `ln -sfn` como recuperación**. A1 debe adjuntar comandos revisados
de recreación del runtime previo y verificación, usando el mismo lock, marcador
y journal y las APIs `runtime_apply/recover` ensayadas. Deben recuperar también
MP completo y CLI, no dejar el vendor del volumen mutable.

## 6. Orden de la única ventana, cuando sea aprobable

| Fase | Responsable | Criterio de salida / abortar |
|---|---|---|
| Aceptación previa | A1 + A2 + operador | SHA/artefactos/backup/comandos/riesgos aceptados explícitamente; sin eso no iniciar |
| Contención | A1 operación, A2 identidad | Mantenimiento y fence probados de HTTP/API/admin/CLI/importadores/cron/jobs; congelar identidad/readmisión |
| Drenaje | A1 + A5 | Inbox/outbox y proveedores con manejo durable/reintentable; nunca ACK y descarte de webhook |
| Snapshot | A3/A1 | Backup coherente fresco local/remoto con pin independiente y restore aislado; no reutilizar ciegamente punto histórico |
| Transición | A1 con A3 | Un lock, marcador durable, migración compatible por SHA, manifests y mounts efectivos |
| Smoke ampliado | A3 + A4 + A5 | DB/HTTP, Core/tema/CLI, admin MP, catálogo aprobado, carrito y checkout sin enviar pedido ni mover dinero |
| Validación comercial | A2 + operador | Stock/precios/COP/cobertura/tarifas/impuestos/legal aprobados; integraciones reales sandbox ya verificadas |
| Apertura gradual | Operador + A1/A2 | Autorización específica de activación; observar errores/colas/deltas y permitir volver a contención |

Smoke de carrito/checkout modifica sesiones y requiere alcance explícito de
la ventana. No es “solo lectura” ni autorización para pedidos/cobros reales.
No ejecutar backlog completo, cobros de control ni despachos al proveedor.
Un fallo previo a apertura mantiene flags inactivos y ventana NO-GO.

## 7. Recuperación y reconciliación

- **Código/runtime:** volver a release previa solo con compatibilidad de DB
  demostrada; recrear consumidores y verificar manifiesto completo/mounts,
  hashes, DB/HTTP/CLI. `rolled-back/runtime-only` no es recuperación comercial.
- **Interrupción:** mantener latch y marcador; no repetir dispatch ni borrar
  journal. Reconciliar bajo lock; ante ambigüedad conservar contención.
- **Datos:** nunca restaurar automáticamente PROD. Preservar estado incidente,
  colas y deltas; restaurar primero en clon sin egress. Con escrituras
  posteriores o historia incierta, `reconciliation-required`.
- **Comercial:** contrastar pedidos, pagos, refunds, webhooks, inventario,
  fulfillment, clientes/consentimientos y jobs desde el backup y horizonte de
  entregas tardías. Usar CRUD Woo/HPOS, identidades durables e idempotencia;
  no cobrar ni despachar otra vez para reparar registros.
- Reabrir solo con conciliación sin partidas inexplicadas y aprobación.
  RPO 24 h/RTO 2 h/retención 30 días siguen siendo propuestas, no garantías.
  Lifecycle observado tenía solo abort de multipart: no prueba retención.

## 8. Matriz comercial actual y aceptación

| Gate | Estado | Dueño / evidencia necesaria |
|---|---|---|
| Lectura actual de PROD/S3 | **BLOQUEADO** | Operador renueva SSO; A3 ejecuta solo preflight revisado |
| Código/CI y pruebas aisladas | PASS por SHA/alcance | A3/A4; no equivale a artefacto final desplegable |
| Adaptador instalado y consumo current | **NO-GO** | A1; paquete/entrypoint/fence y readback real |
| Backup operativo | **NO-GO** | A1/A3; punto fresco ligado a runtime, binds independientes, recurrencia/alertas y política aprobada |
| MP real sandbox | **NO-GO** | Acceso seguro a identidad sandbox válida; egress limitado, aprobación/rechazo/webhook/firma/duplicados/retry/conciliación reales |
| Dropi real sandbox | **NO-GO** | A2/A3; importación/stock y preparación de pedido autorizadas; sin envío real |
| Catálogo/precios/stock | **NO-GO** | A2; productos reales aprobados y leídos, rentabilidad y origen autoritativo; no publicar aún |
| Envíos/checkout colombiano | **NO-GO** | A2; dirección CO, cobertura, tarifas por destino, exclusiones, COP/impuestos y checkout verificados |
| Legal/privacidad/tributario | **NO-GO** | Operador/asesoría competente; identidad y textos finales, obligaciones aplicables y evidencia de aceptación |
| Cron/colas/mensajes | **NO-GO** | A1/A5; un runner controlado, claims/leases, backlog clasificado y fence probado |
| Aceptación A1 | **PENDIENTE** | Review explícita sobre SHA/artefactos/comandos, no comentario de A3 |
| Aceptación A2 | **PENDIENTE** | Identidad/readmisión y decisiones comerciales explícitas |
| Autorización de ventana/activación | **NO SOLICITAR GO aún** | Operador, una sola ventana tras cerrar gates |

Fotos históricas de cero productos o zonas no son inventario actual. Cero
zonas tampoco descarta métodos habilitados en la zona 0: revisar ambas cosas.
La presencia histórica de claves globales MP no demuestra validez sandbox;
no pedir “crearlas porque no existen”. Facilitar acceso/inyección en sandbox
por canal aprobado sin modificar/exportar credenciales de PROD.

**Intervenciones del operador, no tareas de ingeniería:** renovar SSO, habilitar
acceso seguro a identidades sandbox existentes si hace falta, aprobar catálogo/
precios/cobertura/textos y política de continuidad/costos, y finalmente ventana
con alcance exacto. Implementar el adaptador, cobertura de pruebas y cerrar
defectos técnicos corresponde a los agentes, no al operador.
