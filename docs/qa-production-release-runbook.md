# Runbook de release QA → producción

**Estado: preparación, no autorización de despliegue.** El flujo actual BPR
puede construir/verificar código y producir un plan bloqueado; no existe un
adapter activo para instalar en Lightsail. No ejecutar en producción. No
reiniciar, recrear ni cambiar el candidate/servicios QA activos: OC-2 controla
las pruebas comerciales. La autorización específica posterior del propietario
permite preparar componentes **solo QA** (documento SSM, rol OIDC, destino S3
dedicado) con gasto acumulado/comprometido máximo USD 50, umbral preventivo
USD 40 y reserva USD 10; no habilita su uso activo ni despliegue. Ninguna
transición de servicio QA procede hasta coordinar ventana con OC-2 y comprobar
backup restaurable. No cambiar producción, DNS, pagos ni secretos comerciales.

## Invariantes

1. Fuente: un SHA completo de `main` cuyos checks requeridos fueron exitosos
   para ese mismo SHA. Verificar identidad del repositorio, workflow, run,
   attempt y conclusión en una fuente autenticada; un JSON comprometido no es
   provenance.
2. Artefacto: generar una vez desde blobs del SHA, registrar SHA-256/digest y
   manifiesto por archivo, verificar el mismo archivo en QA y producción. No
   reconstruir al promover ni sustituir por otro ZIP de iguales nombres.
3. Ambientes: solo QA y producción. `bakata-dev-2gb` es el nombre histórico del
   host asociado al tráfico público; tratarlo como producción. No usar el rol o
   documento SSM `Bakata-DeployDev`.
4. Aislamiento: QA usa datos sintéticos y credenciales sandbox; nada de su DB,
   secretos, configuración o uploads se copia a producción.
5. Concurrencia: un lock no cancelable compartido entre deploy/backup/rollback,
   preflight y revalidación de destino dentro del lock. Una respuesta de red
   ambigua se reconcilia por ID/estado; nunca se repite una operación incierta.
6. Datos: rollback ordinario restaura el artifact de aplicación anterior. No
   sobreescribir pedidos/pagos posteriores con una base anterior. Toda
   recuperación de DB con transacciones reales requiere autorización,
   conciliación y un destino aislado.

## Estado de los comandos versionados

La construcción del ZIP first-party se puede reproducir localmente:

```sh
python3 scripts/bpr_qa_artifact.py package \
  --commit <SHA_COMPLETO> \
  --output <RUTA_TEMPORAL_UNICA>/bakata-<SHA_COMPLETO>.zip
python3 scripts/bpr_qa_artifact.py verify \
  --artifact <RUTA_TEMPORAL_UNICA>/bakata-<SHA_COMPLETO>.zip \
  --sha256 <SHA256_DEL_ZIP> \
  --commit <SHA_COMPLETO>
```

El ZIP contiene tema `bakata`, `bakata-core` y `bakata-agent-dashboard`; no
incluye WordPress/WooCommerce, plugins terceros, MU plugins, DB, uploads ni
configuración de host. El manifiesto verifica commit y hashes de archivos, pero
no autentica el run CI. `ci.yml` prueba su builder/verificador, pero aún no
publica un artifact de release autenticado para reutilizarlo después en QA y
producción. Por eso estos comandos son verificación offline, **no generan una
release autorizada**.

`scripts/bpr_qa_preflight.py` es un verificador read-only amarrado a la ruta,
host y contenedores QA actuales. Recoge metadata Git, mounts, volúmenes y
challenge Basic Auth; siempre termina `BLOCKED` porque backup/rollback y adapter
de instalación activa no están atestados. No instalar con sus resultados.
`scripts/bpr_promotion.py` y `.github/workflows/bpr-promotion.yml` verifican un
packet comprometido y emiten un plan; `request_execution=true` sigue bloqueado.
No tienen target, OIDC, credenciales, Environment `production` o deploy adapter.

La evidencia adicional de #173 registra un switch de dos releases exactos
(`42eafb28` y `57310a34`) usando `stage_consolidated` y WordPress Docker
desechable en el host QA existente. El pointer anterior fue restaurado tras
fallo inyectado y ambos switches completaron; los hashes de ZIP/overlay y
fingerprints limitados constan en
[`blv-disposable-release-switch-2026-12-05.json`](evidence/blv-disposable-release-switch-2026-12-05.json).
El candidate y los contenedores activos quedaron sin cambios. El harness
provisionador fue one-off, incluyó un class loader de fixture y código de
WooCommerce instalado read-only; no es evidencia de restore/rollback del
servicio activo ni autorización para repetirlo. OC-2 conserva el control de QA.

`scripts/bpr_durable_lease.py` aporta una primitiva host-local POSIX para el
futuro adapter: `flock` no bloqueante serializa procesos vivos y un journal
JSON se escribe con reemplazo atómico, `fsync`, directorio dedicado `0700`,
lock/journal `0600` y propietario esperado. Al cerrar o interrumpir el proceso,
el journal `active` **no** se libera ni caduca; una nueva ejecución queda
bloqueada hasta que un operador reconcilie el fingerprint observado con el
fingerprint previo o candidato. Un fingerprint distinto conserva el bloqueo.
El avance es monotónico (`claimed → preflight → backup → deploy → smoke`);
`rollback` solo se habilita después de iniciar deploy. El estado solo se marca
terminal con smoke candidato verificado o rollback previo verificado.
El `run_ref` ya resuelto no puede reclamarse de nuevo; cada intento/reintento
debe aportar una referencia de ejecución distinta que incluya su attempt.
Cada target debe tener su propio directorio persistente y estable; no alojar el
lease en `/tmp`, dentro del packet ni en el directorio staging.

Esto aún **no es un adapter de despliegue ni un lease operativo en QA**: no
conecta el journal con `execute_transaction`, SSM, Lightsail ni GitHub OIDC, y
no aporta almacenamiento compartido entre hosts. En particular, no ejecutar
esta primitiva para autorizar una modificación activa. La unidad y la prueba de
salida de proceso solo verifican la semántica local; faltan integración con el
adapter, persistencia ante pérdida de host/disco y prueba de concurrencia en el
destino Linux real.

El futuro adapter transaccional inyectado deberá satisfacer un contrato
estricto y sanitizado antes de avanzar:

- **Preflight:** fingerprint exacto del target y checks en `pass` para
  `identity`, `configuration`, `permissions`, `resources`, `services` y
  `compatibility`, todos evaluados mientras se mantiene el lock.
- **Backup fresco:** referencia opaca y SHA-256 ligados al target más
  `restore_status=pass`; un backup no verificable detiene antes del deploy.
- **Smoke post-deploy:** no mutante, ligado al mismo target y digest del set
  completo de artifacts; checks separados en `pass` para WordPress,
  WooCommerce, MariaDB, Bakatá Core y seguridad.
- **Rollback:** SHA-256 exacto de la aplicación anterior y target más los
  mismos checks de salud. Si rollback falla, expira o devuelve checks
  incompletos, esta transacción omite llamar a `release_lock`; eso solo retiene
  autoridad si el adapter implementa un lease persistente que sobreviva el
  cierre del proceso. Un operador debe reconciliar el target y limpiar
  explícitamente cualquier lease. No basta un `flock` cuyo FD se cierra al salir.
  `test_bpr_durable_lease.py` prueba la primitiva local, pero las pruebas BPR de
  transacción siguen sin conectarse a un lock ni servicio real.

## Gates previos para cualquier rehearsal QA autorizada

No ejecutar estos gates contra el QA activo desde este trabajo. OC-2 debe dar
ventana/coordinar primero; los datos comerciales y cambios locales del
candidate se preservan.

1. Revisar PR/CI y dependencias; OC-1 integra luego de gates verdes.
2. Un operador autorizado verifica por fuente autenticada:
   - identidad de la instancia, dominio/entorno, cuenta/región y documento SSM;
   - candidate y overlays preservados, lock/owner/permisos, mounts exactos;
   - filesystem libre (bytes e inodes), Docker disk, memoria/CPU/cgroup y cuota;
   - estado de servicios y compatibilidad: SO/arquitectura, Docker/Compose,
     PHP/extensiones, WordPress, WooCommerce, MariaDB, plugins/tema y Bakatá
     Core; digests de imágenes, salud DB y schema;
   - configuración de seguridad (`WP_ENVIRONMENT_TYPE=staging`, Basic Auth,
     `noindex`, no writes comerciales/pagos activos, credenciales sintéticas),
     permisos de `.env`/config y ausencia de secretos en artefactos/logs.
3. Antes de cambiar aplicación: backup actual, manifest/checksums verificados,
   inventory de imagen/commit anterior, restore de ese backup en Compose nuevo
   aislado y health funcional. No tratar un snapshot S3 existente o `sha256sum`
   como prueba de restore.
4. Obtener artifact y procedencia autenticados de CI, guardar el SHA-256 del ZIP,
   y volver a calcularlo después de cada transferencia/staging. No copiar un
   JSON o archivo a mano como sustituto de la evidencia autenticada. El proceso
   actual no automatiza este handoff y el gate queda bloqueado.
5. Separar los overlays exclusivos de QA del artifact promovible. Rechazar
   conflicto de bytes; no sobrescribir candidate ni ignorar entradas locales.

## Contrato post-deploy requerido

El futuro adapter debe guardar evidencia sanitizada, ligada al mismo target,
commit y digest, y ejecutar solo comprobaciones no mutantes:

- **WordPress:** `wp core is-installed`, versión igual al manifiesto de
  compatibilidad, bootstrap sin error; GET HTTPS autenticado a la página y una
  ruta read-only. En QA, Basic Auth/noindex/bandera staging permanecen activos.
- **WooCommerce:** versión esperada; plugin activo y `WC()->version` disponible;
  lectura del catálogo/Store API permitida para fixture sintética. No ejecutar
  checkout, POST, reembolso ni crear pedidos durante el smoke.
- **MariaDB:** servicio `healthy`, conexión local, `SELECT 1`, versión/schema
  esperados y chequeo de tablas en origen/restauración aislados. No publicar el
  puerto DB ni registrar credenciales/dumps.
- **Bakatá Core:** plugin activo, clases/hooks de arranque presentes y tablas
  propias compatibles cuando apliquen; logs sin datos personales o secretos.
  Los tests PHP de política/firma/recibo son contratos offline, no callback ni
  pago real.
- **Host/seguridad:** IDs de contenedor/mount correctos, filesystem y permisos,
  capacidades/recursos disponibles, endpoint TLS esperado, estado
  `noindex`/Basic Auth y digest de los bytes desplegados.

`401 Basic Auth` sin credenciales es solo una comprobación de barrera, no prueba
de WordPress saludable. Una pasada de preflight tampoco es un smoke
post-deploy.

## Backup, restore, rollback y fallos

La prueba de restauración sintética aprobada usa `scripts/test-backup-restore.sh`
con dos proyectos Compose desechables, volúmenes separados, DB/files/config
aleatorios y pedido WooCommerce sintético. Para repetirla en un entorno local
aislado y autorizado:

```sh
BAKATA_BACKUP_RESTORE_DRILL=1 bash scripts/test-backup-restore.sh
```

El script requiere opt-in explícito, árbol Git limpio y nombres únicos; elimina
solo los proyectos/volúmenes que creó. No usar `COMPOSE_PROJECT_NAME` de un
servicio existente ni apuntar a credenciales/volúmenes del host. Esta prueba no
lee backups S3 ni activa/reinicia servicios Lightsail.

Orden mínimo de transacción futura: lock → preflight con seis gates → backup
verificado → deploy del digest exacto → smoke por componente → confirmar
digest/target → liberar lock. Fallo parcial o pérdida de conexión después de
iniciar deploy: detener, no reintentar; conservar backup/evidencia, reconciliar
estado por ID y hacer una sola reversión del artifact anterior. Si rollback es
ambiguo/falla/no verifica salud, retener el lock, detener todo y escalar; no
lanzar otra reversión. Las pruebas fixture BPR ejercitan checksum corrupto,
staging con permisos amplios, preflight/config fallida, backup no restaurable,
smoke incompleto, pérdida de conexión durante deploy/smoke y rollback fallido;
no usan backend real.

El contrato conserva el directorio staging privado si rollback falla o sus
checks no se pueden verificar. `PromotionError.reconciliation_ref` expone solo
el basename del directorio bajo el `private_staging_root` configurado; contiene
los artifacts exactos de deploy y rollback en modo read-only, para localizarlo
junto al packet y la referencia del backup durante la conciliación. No borrar
ese directorio hasta que un operador cierre la conciliación. En los caminos
pre-deploy y rollback verificado, el staging se elimina. Esto solo preserva
bytes locales: no hace durable el lock ni protege frente a pérdida del host;
eso requiere un lease durable del adapter futuro.

Para una migración de schema, clasificar compatibilidad hacia atrás y forward.
Si el artifact anterior no es compatible con la DB nueva, no hacer rollback de
código a ciegas: seguir un procedimiento de recuperación/migración revisado.
No restaurar snapshots o dumps sobre producción para “deshacer” pagos/pedidos;
usar WooCommerce CRUD/HPOS y conciliación autorizada.

## Promoción real a producción

Solo después de una ruta QA aprobada, misma evidencia de artifact digest,
preflight/backup/restore/rollback y smoke ligado al destino:

1. Confirmación independiente de Ingeniería, Seguridad/Operaciones y
   propietario comercial, cambio, ventana y rollback.
2. Environment `production` protegido con reviewers, rol OIDC y documento SSM
   específicos, permisos mínimos y sin credenciales permanentes. Revalidar
   cuenta, región, instancia y SHA bajo lock. No reutilizar el rol histórico.
3. Deploy manual del mismo digest validado en QA, smoke no mutante, monitorización
   y decisión humana de mantener o rollback.
4. Ante fallo, ejecutar únicamente el rollback de aplicación autorizado,
   comprobar servicio y conciliar pagos; detener ante estado incierto.

## Automatización pendiente (sin traslado manual de JSON)

La automatización segura prevista debe reemplazar el packet JSON comprometido
por una cadena de artifacts ligada a runs autenticados:

1. Un workflow BPR de release recibe un SHA completo; valida que ese commit
   corresponde a `main`, consulta la conclusión de **todos** los checks
   requeridos para ese SHA y construye el ZIP una sola vez desde Git blobs.
2. El mismo workflow genera el manifiesto/hashes, atesta la procedencia del
   build con identidad GitHub Actions y publica ZIP+manifiesto como un artifact
   inmutable/retentivo. Nunca acepta un archivo de evidencia reescrito por el
   operador como provenance.
3. Un flujo QA protegido consume por `workflow_run_id` y nombre, verifica la
   attestation y el digest descargado, y adjunta evidence sanitizada del
   preflight, backup/restore, smoke y rollback a ese digest. Aprobación de OC-2
   y adapter QA dedicado preceden cualquier instalación.
4. Producción consume la referencia de artifact QA (no commit, rama, tag ni
   ZIP reconstruido), vuelve a verificar attestation/digest y aplica gates
   humanos/Environment `production`, target preflight y transacción con rol/
   documento exclusivos.
5. Cada workflow escribe directamente su evidencia versionada o artifact
   firmado y registra `run_id`, `attempt`, `source_sha`, `artifact_sha256` y
   `target_ref_sha256`; ningún operador transcribe JSON entre runs.

**No está implementado hoy:** no se ha añadido publicador/attestor BPR, handoff
de artifacts CI→QA→producción, adapter activo ni OIDC de ambiente. El workflow
actual exige `packet_path` comprometido y es plan-only. Mantenerlo bloqueado
hasta coordinar cualquier workflow compartido con OC-1 y obtener aprobación
específica de los owners de QA/producción; esta propuesta no habilita recursos
ni despliegues.

**Readiness a la fecha:** construcción/hash first-party **PASS offline**;
incorporación #164/#165 **PASS en main**; rehearsal del pointer **PASS aislado
(la evidencia actual del recibo requiere referencia exacta)**; restore completo
synthetic **PASS aislado**; deploy de aplicación en QA **NO-GO**; restore desde
backup remoto/activo **NO-GO**; promoción/rollback en producción **NO-GO**;
autorización comercial **NO-GO**.
