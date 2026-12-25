# Runbook de release QA → producción

> **Histórico.** Producción vigente: [production.md](production.md). El QA alojado ya no existe y se despliega según [ssh-deploy-procedure.md](ssh-deploy-procedure.md).

**Estado: preparación, no autorización de despliegue.** El flujo actual BPR
puede construir/verificar código y producir un plan bloqueado; no existe un
adapter activo para instalar en Lightsail. No ejecutar en producción. No
reiniciar, recrear ni cambiar el candidate/servicios QA activos: OC-2 controla
las pruebas comerciales. No cambiar DNS, IAM, roles/SSM, secretos ni recursos
AWS desde este runbook.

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
por sí solo no autentica el run CI. Los comandos locales siguen siendo
verificación offline, **no generan una release autorizada**.

Los workflows BPR dedicados
`.github/workflows/bpr-release-artifact.yml` y
`.github/workflows/bpr-release-handoff.yml` implementan un publisher manual por
SHA y un verificador automático `workflow_run`. El publisher solo acepta un
commit ancestro de `main`, consulta el run CI más reciente de ese SHA y exige
éxito de las seis lanes y `checks`; construye el ZIP una vez desde Git blobs y
sube ZIP+provenance en un artifact ligado a run/attempt. Al completarse, el
verificador obtiene el artifact por ID desde la API autenticada de GitHub,
vuelve a validar identidad del run/CI y hashes, y publica el mismo ZIP junto a
un receipt sanitizado. No requiere copiar archivos ni JSON entre workflows y
solo necesita permisos `actions:read`/`contents:read`; no tiene OIDC ni acceso
de despliegue.

Esta cadena autentica la asociación run→artifact mediante la API de GitHub y
HTTPS; **no es una attestación criptográfica SLSA/Sigstore**. Los artifacts
tienen retención de 7 días, aún no se ha ejecutado el flujo después de integrar
los workflows, y no existe consumidor QA/producción ni adapter live. El
workflow existente `bpr-promotion.yml` sigue plan-only; ningún resultado de este
handoff autoriza instalación.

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

Un futuro adapter transaccional inyectado deberá satisfacer un contrato
estricto y sanitizado antes de avanzar:

- **Preflight:** `target_ref_sha256` y fingerprint del estado observado, más
  checks en `pass` para
  `identity`, `configuration`, `permissions`, `resources`, `services` y
  `compatibility`, todos evaluados mientras se mantiene el lock.
- **Backup fresco:** referencia opaca y SHA-256 ligados al target, con
  `restore_status=pass` y `pre_backup_fingerprint_sha256` idéntico a la
  observación de preflight; un backup no verificable detiene antes del deploy.
- **Smoke post-deploy:** no mutante, ligado al mismo target y digest del set
  completo de artifacts, con `observed_fingerprint_sha256` igual a ese digest;
  checks separados en `pass` para WordPress, WooCommerce, MariaDB, Bakatá Core
  y seguridad.
- **Rollback:** SHA-256 exacto de la aplicación anterior y target más los
  mismos checks de salud y `observed_fingerprint_sha256` igual a la huella
  previa. El contrato fixture ahora exige un `DurableLeaseStore` target-scoped
  más un `run_ref` único; el journal activo sobrevive el cierre del proceso y
  bloquea nuevos intentos hasta reconciliación explícita. Ante rollback ambiguo
  se conserva el journal y el staging read-only, y se libera el lock transitorio
  del adapter: no basta `flock` por sí solo. El store no está instalado en QA y
  ninguna prueba conecta un servicio real.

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
4. Después de integrar y ejecutar los workflows BPR, iniciar el publisher con
   el SHA completo; confirmar publisher, `workflow_run` verificador y receipt
   con identidad de ambos runs/attempts y los mismos digests. Ambos workflows
   deben pasar y el artifact debe seguir vigente. El handoff descarga/revalida
   automáticamente los bytes; no
   copiar ZIP ni JSON manualmente. Esta capacidad nueva no instala en QA ni
   sustituye sus gates de aprobación, backup o smoke.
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
aleatorios y pedido WooCommerce sintético. Para repetirla en Linux con Docker
local, `flock` y acceso al lock canónico `/run/lock/bakata-deploy.lock`, de
forma aislada y autorizada:

```sh
BAKATA_BACKUP_RESTORE_DRILL=1 bash scripts/test-backup-restore.sh
```

El script requiere opt-in explícito, árbol Git limpio y nombres únicos; elimina
solo los proyectos/volúmenes que creó. No usar `COMPOSE_PROJECT_NAME` de un
servicio existente ni apuntar a credenciales/volúmenes del host. Esta prueba no
lee backups S3 ni activa/reinicia servicios Lightsail.
Windows Git Bash/MSYS y Cygwin se rechazan porque la privacidad ACL del temporal
y `flock` no están verificados; usa el runner Linux de CI, que prepara el lock
canónico en el host descartable.

Orden mínimo de transacción futura: lock → preflight con seis gates y huella →
backup verificado contra esa huella → reclamar lease durable → checkpoints →
deploy del digest exacto → smoke por componente y huella → confirmar journal y
liberar lock. Fallo parcial o pérdida de conexión después de iniciar deploy:
detener, no reintentar; conservar backup/evidencia, reconciliar estado y hacer
una sola reversión del artifact anterior. Si rollback es ambiguo/falla/no
verifica salud, conservar el journal activo y staging read-only, liberar el lock
transitorio para permitir inspección/reconciliación, y detener todo; no lanzar
otra reversión. Las pruebas fixture BPR ejercitan checksum corrupto, staging con
permisos amplios, preflight/config fallida, backup no restaurable/huella
discordante, smoke incompleto, pérdida de conexión durante deploy/smoke y
rollback fallido; no usan backend real.

Separadamente, el adaptador puntual RC3 usa el marcador persistente
`in-progress` como latch durable: `flock` se libera al salir el proceso.
Todo consumidor del lock compartido debe comprobar ese marcador inmediatamente
después de adquirir el lock y antes de Docker, backup o consultas live. No
borrarlo ni lanzar otra reversión; escalar para conciliación autorizada. RC3
sincroniza con `fsync` el directorio de estado y el archivo/entrada del latch
antes del primer `docker compose stop`; si falla esa sincronización, no inicia
el cambio. Este latch no sustituye el `DurableLeaseStore` del contrato BPR
ni autoriza reutilizar el adaptador puntual para otra release.

El contrato conserva el directorio staging privado si rollback falla o sus
checks no se pueden verificar. `PromotionError.reconciliation_ref` expone solo
el basename del directorio bajo el `private_staging_root` configurado; contiene
los artifacts exactos de deploy y rollback en modo read-only, para localizarlo
junto al packet y la referencia del backup durante la conciliación. No borrar
ese directorio hasta que un operador cierre la conciliación. En los caminos
pre-deploy y rollback verificado, el staging se intenta eliminar. Los errores
de cleanup se reportan en `PromotionError.cleanup_error` sin reemplazar el
resultado/causa de deploy o rollback, y el contrato intenta cerrar el lease y
liberar el lock transitorio aun si falló otro cleanup. Si el journal ya quedó
terminal y falla el unlock, no se inicia otro rollback: verificar el journal y
el target antes de cualquier reintento. El journal POSIX local conserva el
lease tras salir el proceso, pero no replica estado ni protege frente a pérdida
de disco o host. No hay reconciliador/adapter de host instalado; cualquier
resolución debe basarse en una observación independiente del target y quedar
documentada antes de limpieza explícita del staging retenido.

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

## Automatización y límites

Implementado en código BPR dedicado (sin modificar `.github/workflows/ci.yml`):

1. `bpr-release-artifact.yml` recibe un SHA completo en `main`, confirma que es
   ancestro de `main`, selecciona el run `ci.yml` más reciente para ese SHA y
   exige las seis lanes y el aggregate `checks` en éxito.
2. Genera el ZIP determinista desde Git blobs una vez, conserva su SHA-256 y el
   hash del manifiesto, y publica ZIP+provenance bajo nombre único por SHA,
   `run_id` y `run_attempt`.
3. `bpr-release-handoff.yml` arranca por `workflow_run`, verifica identidad y
   éxito del publisher, descarga el artifact exacto por API, recalcula hashes,
   valida manifiesto y CI, y sube el mismo ZIP con receipt automático. No
   transfiere archivos/JSON manualmente.
4. `bpr-qa-consumer.yml` escucha el handoff exitoso, referencia el Environment
   `bpr-qa-review`, consulta/valida el artifact exacto y
   emite un plan **blocked**. El Environment requiere configuración de reviewers
   en GitHub settings; el nombre en YAML no demuestra que esté protegido. No
   consulta ni cambia el host QA, no despliega y no ejecuta preflight/backup/
   smoke/rollback.
5. `bpr_qa_fixture_adapter.py` ensaya en memoria la secuencia y rollback
   application-only usando exclusivamente bytes sintéticos. No es un adapter
   host ni invoca Docker/AWS; sus gates de aplicación/DB son simulados y no
   cuentan como smoke operativo. El runtime disposable está aislado en
   `bpr_qa_docker_switch.py` y no se enlaza al consumidor.
6. `bpr_qa_docker_rehearsal.py` ofrece un ensayo local completo, opt-in y no
   conectado al consumer. Solo ejecutarlo sin cargas locales que puedan
   confundirse con sus nombres, con Docker local (no contexto remoto), imágenes
   cacheadas fijadas por digest, WooCommerce con el hash del pin y dos commits
   ancestro explícitos. La opción `--confirm-local-disposable` es obligatoria.
   Ejemplo (sustituir por commits ancestro reales y el archivo ya verificado):

   ```sh
   python3 scripts/bpr_qa_docker_rehearsal.py \
     --repository-root . \
     --previous-commit <SHA_ANCESTRO> \
     --candidate-commit <SHA_DESCENDIENTE> \
     --woocommerce-archive <RUTA_AL_ZIP_PINNED> \
     --confirm-local-disposable
   ```

   Usa redes internas sin puertos, credenciales/datos sintéticos, payments
   desactivados, backup/restauración de DB+volumen WP en target aislado y
   switch/rollback/switch. Sus ZIPs son reconstruidos de commits locales, no
   consumidos del artifact autenticado de GitHub. No equivale a prueba del
   handoff, QA activo, backup remoto ni producción. Si falla tras crear
   recursos, no repetir hasta inspeccionar el scope/workspace único reportado;
   solo limpiar recursos propios que conserven exactamente su label. Un error
   de preflight no crea recursos y limpia su workspace temporal.
   La pasada local con delta first-party se registra en
   [`docs/evidence/bpr-local-docker-rehearsal-2026-12-06.json`](evidence/bpr-local-docker-rehearsal-2026-12-06.json);
   no constituye aprobación de QA ni producción.

7. Para probar la procedencia hasta Docker **solo local**, puede usarse
   `bpr_qa_authenticated_rehearsal.py`. Requiere una copia completa y
   actualizada con ancestry local de `origin/main`, `GITHUB_TOKEN` de lectura
   (`actions:read`, `contents:read`), un handoff exitoso no expirado, commit
   previo explícito y los prerequisitos locales del punto anterior. El token no
   se imprime ni se usa para AWS. No lo ejecutes en el host QA ni en una máquina
   compartida con servicios Docker importantes:

   ```sh
   export GITHUB_TOKEN=<token-de-lectura>
   python3 scripts/bpr_qa_authenticated_rehearsal.py \
     --repository-root . \
     --repository donardi-1997/bakata \
     --handoff-run-id <RUN_ID> \
     --handoff-run-attempt <ATTEMPT> \
     --previous-commit <SHA_ANCESTRO> \
     --woocommerce-archive <RUTA_AL_ZIP_PINNED> \
     --confirm-local-disposable
   ```

   El comando obtiene ZIP, provenance y receipt directamente por GitHub API,
   rechaza run/artifact/bytes que no coincidan y pasa los bytes originales al
   rehearsal; no requiere guardar/transportar un ZIP o JSON manualmente. La
   salida JSON enlaza run/attempt/package/artifact y es evidencia local
   desechable. Hasta ejecutar este comando con un handoff real, el test fixture
   no demuestra esa ruta E2E. Incluso con PASS, el target es solo Docker local:
   no prueba la identidad/permisos/configuración del host QA, no toca QA/producción
   y no autoriza despliegue.

**Todavía pendiente antes de ejecutar o promover:** Full CI y revisión de OC-1
para el SHA que integre estos workflows; ejecución controlada de publisher y
verificador/consumidor plan-only en `main`; confirmación owner-side de
required reviewers para `bpr-qa-review`; retención permanente aprobada y
attestación criptográfica independiente; adapter QA aislado de preflight/
backup/restore/deploy/smoke/rollback, aprobación/ventana OC-2 y validación
controlada. Luego hace falta un consumidor de producción del mismo artifact QA
con approvals comerciales y rol/target propios. La retención actual es solo 7 días. El
workflow `bpr-promotion.yml` continúa exigiendo packet comprometido y siempre
plan-only. No se habilita infraestructura ni despliegue con este cambio.

**Readiness a la fecha:** construcción/hash first-party **PASS offline**;
incorporación #164/#165 **PASS en main**; rehearsal del pointer **PASS aislado
(la evidencia actual del recibo requiere referencia exacta)**; restore completo
synthetic **PASS aislado**; deploy de aplicación en QA **NO-GO**; restore desde
backup remoto/activo **NO-GO**; promoción/rollback en producción **NO-GO**;
autorización comercial **NO-GO**.
