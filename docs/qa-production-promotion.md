# Bakatá — QA y producción, una rama principal

> **Histórico.** Producción vigente: [production.md](production.md). El QA alojado y `bakata-dev-2gb` ya no existen.

**Política operativa vigente (auditoría de solo lectura, 2026-12-05):** solo
existen dos destinos operativos previstos: QA y producción. No hay ambiente Dev
ni rama permanente por ambiente. El nombre histórico `bakata-dev-2gb` no es una
clasificación: por la decisión del propietario y la asociación documentada con
los dominios públicos, debe tratarse como producción. La promoción se vincula a
un commit completo y a los SHA-256 de sus artefactos, nunca a una rama o tag
mutable.

## Inventario AWS observado

Consultas AWS CLI de solo lectura en `us-east-1`, 2026-12-05. No se consultaron
datos de WordPress, objetos/keys de backups, credenciales ni contenido de
secretos; no se hicieron cambios AWS ni DNS.

| Frontera | Observación | Qué no demuestra |
|---|---|---|
| Producción | Lightsail `bakata-dev-2gb`, `running`, bundle `small_3_0`, IP `98.86.5.107`; los dominios públicos documentados son `bakata.store`, `www.bakata.store` y `dev.bakata.store`. | El estado de la instancia no prueba qué commit/código, configuración, base de datos o pagos sirve. No se inspeccionó el host. |
| QA | Lightsail `bakata-qa-2gb`, `running`, bundle `small_3_0`, IP observada `34.197.184.42`, dominio documentado `qa.bakata.store`. La última evidencia BLV versionada reporta candidate `6f4768d`, 9 entradas locales, WordPress/MariaDB running y HTTP 401 Basic Auth. | El reporte está en [`blv-launch-pilot.md`](blv-launch-pilot.md); no se revalidó aquí ni autoriza instalar/recrear. OC-2 conserva el candidate y las pruebas activas. No se verificó runtime comercial. |
| Snapshots Lightsail | `bakata-qa-recovery-20261203-1445z` disponible (60 GiB) y `bakata-dev-pre-upgrade-20261125` disponible (40 GiB). | No prueban consistencia, restaurabilidad, retención suficiente, ni correspondencia con el sitio público. No se leyeron ni restauraron. |
| Backup S3 | `bakata-dev-backups-765761474007-us-east-1`: versionado habilitado, SSE-S3/AES256, bloqueo público completo; ciclo `dev/`: 30 días actuales, 7 días no actuales y abort multipart a 1 día. La métrica diaria StandardStorage observó 738,488,655 bytes el 2026-12-04. | No se listaron objetos ni se verificó un backup individual/restauración. El nombre/prefijo `dev/` no identifica por sí mismo el ambiente que se respalda. |
| BQI | `describe-stacks` confirmó que `bakata-bqi-qa` no existe. Las propuestas BQI EC2 y `infra/bqi-lightsail` no equivalen a un stack nuevo desplegado; #170 solo prueba stage aislado de code+overlay. | No se inspeccionó ni activó ninguna propuesta. No usarla como destino BPR ni aprovisionarla para cerrar esta preparación. |
| Costos | Cost Explorer `UnblendedCost`, 2026-11-01 a 2026-12-01: Lightsail USD 5.1414; S3 USD 0.0059; Secrets Manager USD 1.2001; SSM USD 0.3280; Route 53 USD 1.0365; otros servicios incluidos en el reporte. | Son cargos agregados de cuenta, no atribución por recurso/proyecto ni presupuesto completo. No consultar objetos ni lanzar recursos para refinar el costo. |

El rol OIDC histórico `BakataGitHubDeployDevRole` y el documento SSM
`Bakata-DeployDev` siguen existiendo y el documento figura `Active` versión 1.
La confianza requiere el subject de este repositorio en `refs/heads/main` y la
audiencia `sts.amazonaws.com`; no exige un GitHub Environment ni fija el
workflow llamador. Su policy limita `SendCommand` al documento y managed
instance históricos, pero `GetCommandInvocation` usa `Resource: *` dentro de
`us-east-1`. El workflow `ci.yml` actual no tiene job de deploy ni permiso
OIDC, por lo que no es un camino automático desde CI; el rol/documento siguen
siendo autoridad potencial y requieren decisión explícita del propietario/
seguridad. No fueron revocados ni invocados en esta auditoría.

## Estado de entrega y promoción

- **CI:** `ci.yml` mantiene validaciones y no contiene `deploy_dev`, otro job de
  despliegue ni `id-token: write`. El test BCI rechaza reintroducir el CD Dev
  histórico. No editar workflows compartidos desde este trabajo.
- **QA:** `scripts/bpr_qa_artifact.py` genera un ZIP determinista de código
  first-party ligado al commit y con manifiesto/hash por archivo. El paquete de
  rehearsal BPR incluye política, firma, recibo, recovery de preferencia con
  gate de aprobación y dependencias exactas. La extensión para #171 está en
  esta rama y no se ha ejecutado contra QA. La
  rehearsal usa el mismo digest, scratch privado, lock, smoke PHP/read-only y
  rollback de un pointer aislado. No instala el artefacto en WordPress, no
  cambia Candidate ni prueba restauración del servicio activo. #173 registra
  aparte un switch y rollback de releases exactos en WordPress Docker
  desechable; el JSON confirma candidate y contenedores activos sin cambios,
  pero no es un deploy ni restore del servicio activo.
- **Restauración:** existe una restauración integral sintética en dos proyectos
  Compose desechables, con DB, files, configuración sintética e imagen/runtime
  verificados; la evidencia está en
  `docs/evidence/bpr-full-backup-restore-qa-2026-12-05.json`. No usa el backup
  remoto/real ni restaura el QA activo o producción.
- **Producción:** `.github/workflows/bpr-promotion.yml` valida un packet
  comprometido y guarda un plan sanitizado. `request_execution` no habilita
  ejecución: no hay destino, adapter, OIDC, secretos ni environment production.
  El gate offline tampoco autentica por sí solo CI, approval o provenance.
- **Artefacto de promoción:** falta una ruta autenticada que publique/recupere
  una sola vez el artefacto aprobado en QA y lo presente sin reconstrucción a
  producción. El workflow actual requiere que un packet ya esté comprometido;
  el empaquetado automatizado no sustituye la transferencia/provenance confiable.
- **Incorporación reciente:** #166 (merge `f74608f`) añadió el proposal BQI
  Lightsail, guards y recuperación; #170 (merge `42eafb2`) añadió
  `stage_consolidated`, que extrae el overlay QA del mismo commit, comprueba
  cinco hashes fuente y tres pines de rollback y deja código/overlay separados
  en scratch. Sus tests CI prueban staging aislado; no instalan cambios, migran
  mounts ni verifican rollback de servicios activos. #171 (merge `57310a3`)
  añadió consentimiento explícito QA y pruebas de regresión para pagos
  recuperados; el smoke del paquete BPR de esta rama añade su clase y test, sin
  ejecutarlos en el host. Nada de esto es un deploy QA.

**Resultado global: NO-GO para despliegue real y para apertura comercial.** No
se despliega producción, no se modifica DNS, no se reinicia/recrea QA y no se
habilita una ruta de pagos. Véase la [matriz BPR y evidencia](bpr-production-readiness.md)
y el [runbook de promoción](qa-production-release-runbook.md).

## Próximos gates autorizados

1. OC-1 revisa e integra cualquier cambio una vez que los gates estén verdes.
   La rama principal no se promueve por sí sola.
2. Resolver con propietarios la identidad runtime/owner de ambos destinos y
   revisar explícitamente la autoridad residual del rol OIDC/SSM histórico.
3. Completar la ruta autenticada de artifact/provenance y un adapter QA-only
   revisado, manteniendo el mismo SHA-256 desde CI hasta smoke y promoción.
   #166 y #170 ya están en main; revisar los guards, pins y overlay
  `infra/bqi-lightsail` antes de cualquier transición QA. #173 añadió
  evidencia de switch desechable (commits `42eafb28`→`57310a34`), sin cerrar
  backup/restore/rollback activo ni autorizar otra rehearsal. #169 BIF y #172
  siguen abiertos e independientes al momento de esta actualización.
4. Obtener evidencia real autorizada de preflight, backup remoto y restore
   aislado, permisos, recursos, servicios/versiones, smoke post-deploy y
   rollback de aplicación. Mantener datos sintéticos para rehearsals.
5. Para producción: Environment protegido, rol y documento SSM exclusivos,
   ventana/aprobaciones humana, backup verificado y gates independientes
   comerciales/seguridad. No autorizar por la sola existencia de un plan.

## Historial de decisión

- La propuesta inicial tenía fase de retirada de `deploy_dev`; esa retirada ya
  está en `main`. No eliminó el rol/documento IAM/SSM ni los scripts históricos.
- La alternativa BQI EC2 permanece como propuesta no provisionada. No es un
  sustituto automático del QA Lightsail que ya existe.
- Los procedimientos CD-02 siguientes conservan la secuencia de auditoría y
  rehearsal previa; léanse como historial con los límites anteriores, no como
  permiso de ejecución.

## CD-02A — artefacto de código propio

`scripts/bpr_qa_artifact.py` genera un ZIP determinista sin sobrescritura a partir de blobs Git del SHA completo. Incluye únicamente tema bakata y plugins bakata-core y bakata-agent-dashboard; no empaqueta .env, base, uploads, plugins de terceros, MU plugins ni configuración de host. Verifica límites, rutas, archivos regulares, colisiones, digest del ZIP y manifiesto canónico por archivo. El verificador necesita SHA y digest de una fuente confiable; no autentica por sí solo CI ni autoriza despliegue. Foundation reutiliza la suite test_bpr*.py y genera/verifica el paquete contra el checkout de CI; no lo instala, publica ni promueve. El siguiente gate es compatibilidad con los mounts reales de QA, preservación de overlays y backup/rollback activo. Artefacto de código propio, no release completo de imágenes, WordPress, dependencias, servicios Python o infraestructura BBA. No usar para sustituir el candidate ni instalar en producción.

## CD-02B.1 — preflight de montaje y preservación de QA

SSM d00a0b40-ac88-454c-9645-4513ddd45e00, Success: candidate 6f4768d,
9 entradas locales, HTTPS 401. WP monta en lectura desde candidate el tema,
bakata-core y MU plugins; el dashboard BBA no tiene bind independiente.
WP y MariaDB tienen volúmenes separados. Existen cambios de Compose, QA Guard,
validación, ajustes de carrito y recuperación de Mercado Pago (incluida
PreferenceRecovery.php no versionada en el checkout QA); no sustituir el árbol.
PR #156 contiene parte de esta recuperación pero sigue draft y con blockers;
no fusionarlo ni copiar sus secretos/configuración por esta fase.
El lock histórico bakata-lightsail-qa.lock existe con modo 0644; revisar
propiedad, uso y coordinación antes de un instalador real.

`scripts/bpr_qa_preflight.py` verifica solo en el host QA fijo, con artefacto
CD-02A y digest esperado, metadatos Git (porcelain -z, categorías y hash),
montajes exactos de WP/DB, volúmenes separados y challenge Basic Auth.
Rechaza cambios locales, montajes inesperados, faltantes o incorrectos; no
imprime nombres de cambios ni datos/secretos. El doble muestreo detecta
cambios de metadatos, no cambios de contenido que conservan el mismo status.
No adquiere lock ni certifica snapshot consistente, autenticación de CI,
aislamiento de red o estado de pagos. Siempre devuelve BLOCKED/exit 2,
incluyendo con layout limpio: backup/rollback y adaptador no atestados.
No se ejecuta como installer ni contra producción. Seis tests offline en
suite existente test_bpr*.py. La inspección SSM fue real; el nuevo código
todavía no se ejecutó sobre QA con un artefacto.

Siguiente: reconciliar los overlays mediante una revisión versionada y
preservar una copia privada de los cambios de QA; decidir montaje de los tres
componentes sin reemplazar volúmenes/configuración, validar lock y backup
operativo y probar rollback en un candidato desechable antes de activar CD.

## CD-02B.2–3 — respaldo privado y reconciliación comprobada

Foundation 47547914523 PASS. SSM 2eed0c63-e3ed-4658-b817-462ab14bab54:
cinco blobs exactos respecto a #156 (8e1451b), tres diferencias de bytes.
SSM 9d2dd685-0bc7-4258-b706-cf5a05f204d7: ocho archivos, 63466 bytes,
respaldo privado bajo lock QA, manifest SHA-256
6b814c0198e93efd793e0d7577463360b3447713535adae38ee71644497ba7a8.
No DB, .env ni caché; no es respaldo operativo ni externo. Candidate sin cambios,
HTTPS 401. SSM 707220c2-80d3-4526-bfc0-8ca54ca1a3fc: ninguna diferencia por línea.
SSM 398677ee-32eb-4a14-83a6-a2fb51723a68: equivalencia de bytes tras CRLF→LF
(104 Compose, 68 validator, 9 cart-remove-batch). SSM
bb3c8883-7876-4181-a395-d51b8bd4a890: los ocho originales siguen coincidiendo
con respaldo y los ocho blobs normalizados coinciden con GitHub. Todos Success.
No modificar los originales para normalizar.

`scripts/bpr_qa_overlay.py` registra los ocho SHA-256/blob esperados y permite
CRLF exclusivamente para los tres archivos comprobados. Verifica el objeto
Git exacto con verify-reference (requiere que el commit #156 esté disponible
localmente) y, separadamente, los archivos y respaldo exactos en QA con
verify-qa; no lee contenidos de secretos, no imprime código y no instala.
El resultado no autoriza release; un status Git idéntico no prueba ausencia
de cambios fuera de los ocho archivos, ni consistencia transaccional bajo
concurrencia. No reemplaza un backup operativo ni autoriza fusionar #156.
Cinco pruebas offline añadidas a la suite existente. El verificador nuevo
requiere CI y ejecución posterior; la evidencia anterior proviene de SSM.

Los ocho archivos tienen fuente versionada, pero no todos están integrados
en main. Falta una composición revisada que mantenga los guardrails del
entorno sin activar Mercado Pago fuera de QA ni importar infra BQI histórica,
y un adapter de montaje/rollback. Conservar #156 intacto y la copia privada.

## CD-02B.4A — staging de código y overlay separados

La integración de #163 sobre d910f07 conserva exactamente el workflow
paralelo BCI y su manifiesto de pasos/digest. La generación/verificación
del artefacto real del checkout se ejecuta dentro de test_bpr_qa_artifact.py,
en la suite BPR ya existente. No se agrega un workflow.

`scripts/bpr_qa_stage.py` es una primitiva de staging, sin CLI ni ejecutor
Docker/SSM. Valida el ZIP y consume los mismos bytes ya verificados, sin
segunda apertura del archivo para extraer. Construye dos árboles privados:
code (artefacto base) y qa-overlay (ocho archivos de #156 exactos y fijados
por SHA/blob, desde un repositorio que contenga dicho commit). No mezcla
overlay con el artefacto que se podría promover a producción. Si
PreferenceRecovery.php u otro archivo colisiona con bytes distintos en el
release, rechaza la composición. Verifica el inventario y hashes después
de escribir; ejecuta rollback inyectado y promoción del pointer efímero
reutilizando BPR, con verificación de los archivos de ambos árboles.
El receipt identifica ambos digests; la publicación del directorio se
hace por rename en el scratch privado y no cambia mounts activos.
Cinco tests de fixture cubren composición, conflicto, integridad y permisos.
No hay adapter live, no acredita rollback de contenedores ni backup
operativo, no prueba hooks/pagos ni activa el dashboard. La prueba
de integración con el commit #156 real y una pareja Compose desechable
sigue pendiente. #156 no se fusiona ni modifica.

## CD-02B.4C.3A — contrato de cambio de contenedor desechable

#163 merge 088ec56, Foundation 47556060142 PASS. Evidencia post-merge en #163: respaldo DB en caliente importado en MariaDB sin red (68 tablas), y respaldo de archivos/config QA extraído y comparado (10184 archivos). Son copias locales separadas temporalmente, no snapshot coordinado, no backup externo.

`scripts/bpr_qa_switch.py` añade contrato de recreación de WordPress para una topología desechable con adaptador inyectado. Exige nombres exclusivos bakata-cd-*, identidades completas, imagen estable, red interna, sin puertos y aprobación de pagos 0. Verifica release anterior/candidato, estado sintético, identidad de DB/volúmenes/red e ID distinto de WordPress; ensaya candidato→rollback anterior→candidato y devuelve evidencia sin autorización. El adaptador debe verificar bytes, ownership/labels, aislamiento real y lock. Seis tests offline (suite BPR existente); no ejecutor live ni modificación de workflow. El rollback no restaura una DB antigua; si cambia identidad persistente o falla la recuperación, bloquea. Un rollback fallido o ambiguo no se reintenta automáticamente. Falta prueba Docker con dos árboles de código reales, backup coordinado, ventana aprobada, adaptación del lifecycle a mounts nuevos y protección IAM. No ejecutar el wrapper histórico deploy (approval=1) para CD.

## CD-02B.4C.4 — adaptador Docker versionado (solo desechable)

Foundation 47557549502 PASS y SSM fe792333-29cd-4670-bd20-93b0904b992d PASS del contrato anterior. Se versiona la lógica de recreación en scripts/bpr_qa_docker_switch.py con seis tests adicionales. Solo acepta scope bakata-cd-* y workspace temporal privado bajo /opt/bakata-qa; valida etiquetas, imágenes cacheadas exactas, red interna, volúmenes locales, identidad persistente, mounts ro, hash de árboles, credenciales sintéticas y approval=0. Elimina exclusivamente el ID de WordPress desechable verificado, nunca DB/volúmenes. El caller mantiene lock, crea y limpia recursos y marcadores. No tiene CLI, bootstrap autónomo ni adapter del QA activo. No acepta nombres de servicios live. No acredita por sí mismo la aprobación de mantenimiento ni un backup coordinado. Falta ejecutar esta versión exacta del adapter en Docker y verificar el CI; la prueba SSM anterior usó un adapter equivalente no versionado. No se modifica el workflow ni se habilita CD.

## CD-02B.5 — lease durable integrado al contrato offline

`scripts/bpr_durable_lease.py` aporta un journal POSIX target-scoped (directorio
persistente `0700`, archivos `0600`, propietario y ancestros validados),
escritura atómica/`fsync`, lock de proceso y reconciliación fail-closed. La
transacción fixture exige ese store y un `run_ref` por intento; enlaza el
fingerprint de preflight con el backup y confirma los fingerprints candidato o
previo en smoke/rollback. Un journal activo tras crash o rollback ambiguo
bloquea ejecuciones siguientes; staging exacto queda read-only para conciliación
explícita. El lock transitorio se libera, pues la autoridad durable es el
journal, no el descriptor `flock`.

La suite usa únicamente adapters/targets fixture. No existe instalación del
journal, almacenamiento compartido, adapter Docker/SSM, reconciliador de host
ni ejecución QA/producción. En el estado CD-02B.5 tampoco había provenance
autenticada; la propuesta CD-02B.6 de esta rama añade solo el handoff CI
run-bound, pendiente de integrar y ejecutar en `main`. El workflow de promoción
permanece plan-only; cualquier wrapper, store persistente, almacenamiento de
evidencia u operación QA requiere revisión de OC-1 y coordinación/ventana de
OC-2. No usar esta integración como autorización de despliegue.

## CD-02B.6 — publisher y verificador automático de artifact (propuesto)

`.github/workflows/bpr-release-artifact.yml` acepta en `main` un SHA ya
integrado, exige que el commit sea ancestro de `main` y busca el run `ci.yml`
más reciente para ese SHA, consultando los jobs de su intento exacto. Solo
publica si concluyeron `offline_contracts`,
`backup_restore`, `store_runtime`, `browser_admin`, `browser_catalog`,
`browser_commerce` y `checks` con `success`. Construye el ZIP una vez desde Git
blobs y sube `bakata-release.zip` junto a provenance generada por el workflow,
atada a repository/workflow/run/attempt/source SHA y hashes del ZIP/manifiesto.

`.github/workflows/bpr-release-handoff.yml` escucha el `workflow_run` y valida
vía API autenticada identidad, branch, evento, jobs del intento y artifact ID
del publisher. Su checkout queda fijado al SHA del evento; el receipt registra
también run/attempt/commit del verificador. Descarga bytes del run exacto,
comprueba provenance, revalida el CI asociado, verifica SHA/manifest del ZIP y
publica el mismo ZIP con un receipt sanitizado.
No hay traslado manual de JSON o ZIP. Los permisos son `actions:read` y
`contents:read`; el handoff no usa OIDC ni tiene autoridad de despliegue.
El verificador elimina `Authorization` en redirects cross-origin y solo admite
HTTPS.

Estado: fixture-only y **sin ejecución en `main`**; los artifacts expiran a los
7 días. La asociación se autentica consultando GitHub API y la descarga del
artifact inmutable del run; no es attestación criptográfica SLSA/Sigstore. Aún
falta ejecutar el flujo integrado, conservar artifacts con política/costo
aprobados y crear un consumidor QA de despliegue con Environment/reviewers OC-2
y adapters aislados. El consumidor plan-only de CD-02B.7 no acredita esa
protección ni ejecuta preflight. `ci.yml` no se modifica y el plan/promoción
existente sigue bloqueado.

## CD-02B.7 — consumidor QA plan-only y contrato de aceptación fixture

`.github/workflows/bpr-qa-consumer.yml` escucha únicamente la finalización
exitosa del verificador BPR en `main` y referencia el Environment
`bpr-qa-review`. Con permisos `actions:read`/`contents:read`, consulta la API
por el run/attempt exacto, exige el job `verify`, descarga el artifact ligado a
ese run y valida receipt, provenance, digest y manifiesto. No acepta un ZIP o
JSON entregado por operador.

El resultado siempre es un plan **blocked**: el consumidor no tiene OIDC,
secretos, target ni adapter; tampoco ejecuta el preflight del host, backup,
restore, deploy, smoke o rollback. La referencia a un Environment no prueba
que GitHub tenga required reviewers configurados. OC-1/owner debe verificar
esa protección en settings antes de habilitar el workflow, y OC-2 debe aprobar
ventana antes de cualquier futura operación contra QA activo.

`scripts/bpr_qa_consumer.py` añade además un contrato estrictamente
`qa-fixture`: valida seis dimensiones de preflight, backup con restore
confirmado en destino aislado para aplicación, DB, configuración y uploads,
smoke read-only de WordPress/WooCommerce/MariaDB/Bakatá Core/seguridad y
rollback solo de aplicación contra fingerprint previo. Rechaza drift,
corrupción o restore incompleto y prohíbe que la evidencia fixture autorice
despliegue o restaure la DB activa. Sus pruebas son contrato de datos, no
rehearsal de un host ni evidencia QA operativa.

Estado: nuevo consumidor sin ejecutar en `main`; retención 7 días; sin
adapter activo. La aprobación/configuración externa del Environment,
consolidación #180/#185, preflight real autorizado, backup/restore, smoke y
rollback de la aplicación siguen pendientes. Producción permanece NO-GO.

## CD-02B.8 — lifecycle adapter QA exclusivamente fixture

`scripts/bpr_qa_fixture_adapter.py` concreta un adapter **solo en memoria**:
admite únicamente IDs `qa-fixture-*` y bytes sintéticos. Ordena preflight,
captura un snapshot lógico, restaura aplicación/DB/configuración/uploads en una
copia aislada, simula el cambio de aplicación, valida checks read-only y fuerza
una pérdida de conexión después de smoke para recorrer rollback de aplicación.
Comprueba que la DB original no cambie y no la restaura durante rollback.
Rechaza configuración incorrecta, restauración aislada fallida, digest
corrupto, conexión perdida, drift de DB y rollback ambiguo; no reintenta.

La evidencia v2 se valida con el consumidor fixture y declara explícitamente
`qa-fixture`, `live_target_accessed=false`, `deployment_authorized=false` y
`live_deployment_performed=false`. El módulo no importa ni invoca filesystem,
Docker, red, AWS o credenciales; tampoco hay workflow que lo ejecute. Sus
checks de WordPress/WooCommerce/MariaDB/Core son gates sintéticos por huellas,
**no** smoke de software ejecutándose ni evidencia de QA activo. Para pruebas
del runtime disposable sigue separado `bpr_qa_docker_switch.py`; no se ha
conectado ese adapter al flujo activo.

Validación local:
`python -m unittest discover -s scripts -p test_bpr_qa_fixture_adapter.py -v`.
Resultado PASS solo prueba el contrato fixture. Antes de cualquier ensayo de QA
activo siguen obligatorios Environment/reviewers verificados, coordinación y
ventana OC-2, backup/restore operativos y revisión OC-1; producción continúa
NO-GO.

## CD-02B.9 — runtime completo en Docker local desechable

`scripts/bpr_qa_runtime_package.py` ensambla sin executor un runtime reproducible
desde un ZIP ya verificado por `bpr_qa_artifact`: reemplaza únicamente
Theme/Core/Dashboard con sus bytes y manifiesto, conserva WooCommerce y los
MU-plugins desde el pin WooCommerce y los blobs del commit declarado, y reporta
por separado el hash del artifact, el hash base común y el árbol final.
Rechaza corrupción, drift, symlinks, rutas ajenas al allowlist y destinos
existentes; no sobrescribe.

`scripts/bpr_qa_docker_rehearsal.py` es una prueba opt-in local, separada del
consumer. Requiere confirmación explícita, Docker local/Linux, imágenes ya
cacheadas por digest y WooCommerce 11.3.1 con SHA fijado. Para dos commits
ancestro construye y valida ambos ZIP localmente, ensambla ambos runtimes,
levanta WordPress/MariaDB con redes `--internal`, volúmenes y nombres aleatorios
etiquetados, bloquea pagos y no publica puertos. Comprueba WordPress,
WooCommerce, MariaDB, Bakatá Core y guardas QA; captura dump SQL y volumen WP,
los restaura en otra red/volúmenes y recorre switch→rollback de aplicación→
switch. El `siteurl` sintético es el host QA canónico porque un MU-plugin solo
carga `PreferenceRecovery` bajo esa política; el servicio permanece aislado,
sin DNS/puertos ni llamadas a proveedor.

**Límite y estado del ensayo existente:** los ZIP de la pasada del 2026-12-06
se generaron desde commits Git locales; esa pasada no descargó/verificó handoff
autenticado de GitHub ni receipt/provenance. Pasó con delta first-party real (`5ef32ff` →
`d6aa5f5`): artifact SHA `0147ba…f2517` → `150474…0a28e`, runtime SHA
`c9d459…61846` → `791a7c…0f09d`; WordPress/WooCommerce/MariaDB/Core pasaron
smoke, 64 tablas y opción sintética se conservaron en el restore aislado, el
volumen WP se restauró, y switch→rollback inyectado→switch pasó. Los recursos
con el scope exacto se verificaron ausentes después del cleanup. Véase
[`bpr-local-docker-rehearsal-2026-12-06.json`](evidence/bpr-local-docker-rehearsal-2026-12-06.json)
para digests completos e imágenes.

Esto acredita únicamente el runtime local desechable, no consumer automatizado,
provenance autenticada, despliegue QA, restore remoto/activo ni promoción. El
rollback probado cubre aplicación, no DB. Una falla posterior a crear recursos
preserva scope/workspace para diagnóstico; un error de preflight limpia el
workspace sin crear Docker resources. Nunca hace wildcard cleanup. No invocar
contra Docker remoto, QA activo, AWS ni producción.

## CD-02B.10 — rehearsal local enlazada al handoff autenticado

`scripts/bpr_qa_consumer.py::fetch_verified_handoff` comparte con el consumer
plan-only la validación del run/attempt exitoso, job `verify`, artifact exacto,
receipt/provenance, ancestry de `main`, digest y manifiesto. Retorna los bytes
del `bakata-release.zip` ya validados, sin escribir un artifact ni alterar el
plan bloqueado del workflow.

`scripts/bpr_qa_authenticated_rehearsal.py` usa esa única ruta de lectura y pasa
los mismos bytes (sin volver a construir el ZIP desde Git) al rehearsal Docker
local. `bpr_qa_docker_rehearsal.py` vuelve a verificar tamaño, SHA, commit y
manifiesto antes de crear cualquier recurso Docker; el resultado enlaza run,
attempt, commit de handoff, SHA del paquete, artifact y manifiesto. Requiere
`--confirm-local-disposable`, token GitHub solo de lectura, el commit previo
explícito y el WooCommerce fijado. Mantiene endpoint Docker local, imágenes por
digest, redes internas, pagos desactivados, backup/restore aislado y cleanup por
label exacto. No tiene OIDC/AWS, ruta de host QA, permisos de despliegue ni
workflow que lo invoque.

Pruebas unitarias actuales verifican la ruta API con fixture y que los bytes
transferidos al runner sean idénticos; no se ha consumido todavía un handoff
autenticado real con Docker en esta rama. Por tanto **no** se afirma validación
E2E autenticada, preflight IAM/configuración del host QA, restore remoto,
smoke/rollback del host QA ni readiness comercial. El consumer del workflow
sigue plan-only; decisiones OC-1 sobre #180/#185, reviewers, aprobación y
ventana OC-2 siguen siendo gates externos. Producción continúa NO-GO.
