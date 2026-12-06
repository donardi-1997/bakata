# Registro de avance MVP autónomo — 2026-12-06

Este documento registra el estado del trabajo al corte de integración del PR
#199; no es un indicador en vivo del estado posterior del repositorio.

## Base y control de cambios

- Base revisada: `origin/main` / `HEAD` `88e301664d715861eded7135601858264bd4ebc1` (incluye #198).
- CI de `main` para ese SHA: run `47605640463`, `checks` exitoso.
- Código publicado en la rama `autonomous/mvp-2026-12-06`, commit `222bcba69813ec10e8cc3961af1b556c95a4c12d`; el head validado al corte era `46b289aa3cbb1a6dca5e5c143cac3055823b173f` (seguimiento documental).
- PR #199 estaba abierto como draft, limpio contra `main`; sus seis lanes paralelas y `checks` estaban aprobados.
- Full CI autoritativo para ese head: run `47608597929`, conclusión `success`, SHA exacto `46b289aa3cbb1a6dca5e5c143cac3055823b173f`.
- Al corte de este registro, no se había integrado ni desplegado.
- Producción continúa en el último SHA confirmado por el propietario, `49f338d`; no se volvió a consultar ni modificar AWS en esta sesión.

## Cambios técnicos locales

### BIF / búsqueda fundamentada

- Las referencias manuales ahora deben ser relevantes para el tipo de producto y preservar sus medidas antes de ofrecerse al selector.
- `LIMPIA VASO` conserva únicamente la hipótesis específica con cepillo, ventosa y vaso/copa; no generaliza por ID ni certifica equivalencia.
- La salida de búsqueda fundamentada vuelve a filtrarse contra la observación original, no solo contra la frase elegida.
- No se llamó Bedrock, AgentCore ni ningún proveedor; no se repitió el piloto 324 ni se persistieron referencias nuevas.

### COD / WooCommerce HPOS

- La lectura HPOS incluye el método real de pago y `confirmCod()` rechaza pedidos que no sean COD.
- El salto a `processing` permanece bloqueado para impedir fulfillment de un COD impago.
- Un fallo con pedido comprobablemente intacto libera solo el claim de deduplicación y permite reintentar con la misma clave; ante resultado incierto se conserva el claim.
- El COD sigue pendiente/no pagado y el preview de fulfillment permanece restringido. No se crearon pedidos reales, cobros ni despachos.

## Validación local

- `python scripts/bci.py fast`: aprobado en el árbol de trabajo basado en `88e3016`; 76 pruebas BCI, inventarios de dependencias/seguridad/workflows, diseño, CSS y ambos Compose checks.
- `python scripts/bci.py affected --plan-only`: clasifica las rutas como `shared`; el plan conservador exigió Full CI con `offline_contracts`, `backup_restore`, `store_runtime`, `browser_admin`, `browser_catalog` y `browser_commerce`.
- Suites de inteligencia: `test_grounded_query` 7, AgentCore/worker/operador 18, observed-market 3, matching 7 y market-run 17, todas aprobadas.
- PHP 8.3 en contenedor local: todos los tests BCC offline y lint de `src/WhatsApp/*.php` aprobados. `test-bcc-runtime.php` se omite fuera de WordPress; sus casos HPOS desechables requieren confirmación de `store_runtime` en Full CI.
- Full CI de PR #199 valida el runtime WooCommerce/MariaDB y la regresión COD en órdenes sintéticas; no valida medios de pago QA ni autoriza acciones comerciales.

## Revisión de PR y bloqueos

Inventario GitHub consultado el 2026-12-06:

- #177 continúa draft, head `c0508ae0`, en conflicto con `main`, sin checks vigentes en su head actual. No fusionar ni repetir su corrida BBA parcial. La revisión local recomienda rescatar solo fixtures/contratos offline; el preflight anterior observó cuenta AWS distinta a la autorizada y falta evidencia/permiso `GetObjectVersion`.
- #179 y #180 continúan draft, apilados sobre ramas BPR/BLV; el inventario actual no presenta checks en sus heads.
- #182, #183 y #185 continúan draft y detrás de `main`; sus checks verdes son de heads previos. La revisión de #182 confirma que el cálculo de offset es aritméticamente correcto solo si el contrato remoto es base-cero, todavía no verificado; su workflow tampoco prueba el flag nuevo. Mantener desactivado y draft hasta cubrirlo en CI y verificar contrato autorizado.
- #185 está bloqueado además por decisión OC-1 pendiente sobre implementación de lease duplicada con #180. Su CI es del SHA antiguo, no demuestra recuperación/backup en host activo y no autoriza rebase, QA ni producción. Mantener ambos drafts intactos hasta resolver el orden.
- Al corte, #199 era el único PR creado en este tramo; no se cambiaron otros PR. La rama publicada contenía los cambios en revisión y este registro.
- No se modificó AWS, QA ni producción.

Persisten los gates comerciales: checkout QA sin medio de pago confirmado; Mercado Pago requiere compatibilidad QA, sandbox, callback/webhook y E2E autorizados; BBA conserva el resultado parcial/ambiguo y el bloqueo de acceso S3; fuentes/costes/equivalencias BIF requieren autorización y verificación. No hay aprobación de primera venta.

## Costos y siguiente paso

- Gasto AWS/Bedrock/AgentCore/proveedor: USD 0 en este tramo; sin llamadas externas comerciales.
- GitHub Actions: dos despachos Full CI (#47608170618 y #47608597929) y un workflow de PR (#47608582018); el cargo/cuota incremental no está disponible en este checkout.
- Siguiente paso: cerrar la revisión técnica independiente de #199; si no hay hallazgos, integrar solo el código ya validado. Luego avanzar con la aceptación de gateway en sandbox QA, sin cargos reales. Mantener cualquier despliegue bloqueado por sus gates independientes.

## Addendum — corte previo a commit/Full CI de las correcciones de #199

- En el head documental `feb8aa1`, Full CI `47609782045` y el workflow de PR
  `47609765707` concluyeron exitosamente para el SHA exacto
  `feb8aa1d6cc5a1017208e07e10ad84a18f4caec1`; esos resultados no cubren las
  correcciones locales descritas abajo.
- BIF ahora rechaza dimensiones/valores medidos no observados en el candidato,
  incluido conteo de paquetes; cubre singular/plural y formas `2-pack`,
  `pack x 2` y `set de 2`. El matcher ordinario requiere la misma dimensión y
  los mismos valores medidos en comparación uno-a-uno; no compara un listing que
  omita medida o cantidad conocida. Multiplicadores `2 x 500 ml`, `2x500ml` y
  `500 ml x 2` conservan la cantidad; un número de medida después de `pack` no
  se confunde con unidades del paquete. `1.000` y `1,000` unidades se interpretan
  como 1000, y conteos fraccionarios inválidos fallan cerrados. Conteos discretos
  exigen igualdad entera exacta; tolerancia 10% queda solo para medidas físicas.
- COD: duplicados `in_progress` nunca informan éxito, incluso si `processing`
  ya es visible; únicamente la llamada propietaria puede completar el claim al
  regresar y confirmar el estado. El adaptador Woo real sigue rechazando
  `processing`. Fallos comprobados sin cambio liberan su claim; lectura incierta
  o evento legacy sin detalle queda bloqueado para conciliación manual, sin
  expiración automática que pudiera solapar procesos.
- Regresiones focales locales: matching 9, grounded query 10, AgentCore
  discovery 8 y contratos COD PHP aprobados. `bci fast` aprobó (76 pruebas
  BCI, inventarios, diseño, CSS y Compose); PHP 8.3 lint y pruebas BCC offline
  aprobaron; el test Woo runtime se ejecuta solo en `store_runtime` CI.
- La ejecución agregada de todos los tests Intelligence directamente en
  Windows no es compatible con este host (`fcntl`, `sqlite3.setlimit`, OpenSSL
  Unix y expectativas POSIX de permisos/newlines). Se conserva como limitación
  de entorno; las suites afectadas de este cambio sí pasaron focalmente y CI
  Linux es el gate autoritativo.
- La revisión independiente final COD concluyó sin bloqueos: no se expiran
  claims ambiguos por tiempo y no se reporta éxito de un duplicado mientras la
  llamada propietaria siga en curso. Revisiones BIF hallaron brechas de
  parser/matching; se añadieron regresiones, incluida la distinción entre
  `pack 500 ml` y cantidad 500, y la revisión independiente final del matcher
  concluyó sin bloqueos. `affected --plan-only` clasifica el conjunto como
  `shared`, por lo que Full CI y sus seis lanes son obligatorios.
  El árbol local todavía requiere commit, push, Full CI exacto y checks nuevos
  de PR antes de cambiar el draft o integrar. No se operó AWS, QA ni producción.
- Costo AWS/Bedrock/proveedor: USD 0 en esta revisión. El costo incremental de
  GitHub Actions no está disponible; el Full CI exacto de estas correcciones
  aún debe despacharse.

## Addendum — regresión COD y candidato de importación BBA (2026-12-06)

- COD: la rama `test/cod-processing-regression` añade únicamente comentarios y
  fixtures sintéticos; no cambia la política ni crea actividad comercial. La
  revisión independiente no encontró un defecto funcional. Las regresiones
  comprueban que `processing`/COD sin fecha pagada no produce confirmación ni
  evento y que el preview lo rechaza; una ampliación compara estado, método,
  fecha pagada, total, reembolsos y líneas antes/después. `bci fast` pasó
  (76 pruebas); PHP lint pasó con la imagen fijada del repositorio.
- El plan afectado para COD requiere Full CI (`offline_contracts`,
  `backup_restore`, `store_runtime`, `browser_admin`, `browser_catalog`,
  `browser_commerce`). El head publicado `659edd89cde727d9e2c9e694d4dad7311ccab18a`
  incluye la prueba inicial `ab936d3` y los snapshots reforzados. Full CI
  `47633391290` pasó para ese SHA exacto. El PR #202 está abierto; sus checks
  específicos de PR seguían en curso al corte. No se ha integrado ni operado.
- BBA: `f50eb34` cambia el importador local de AWS CLI a boto3, conservando
  bucket/clave fijos, `ExpectedBucketOwner`, `VersionId` en HEAD/GET y límite
  de cuerpo. Pasaron 10 pruebas mockeadas de infraestructura, la suite BBA
  completa (48 pasaron, 2 omitidas por requerir Linux), `bash -n`, `--help` y
  `bci fast` (76 pruebas). Full CI `47633626419` pasó para el head exacto
  `1e0de0c9a300d03d5d1730e7102ae00cc2f0aeb6`. `bci affected --plan-only`
  clasificó el cambio como `shared`/Full CI. Aún no hay PR ni despliegue.
- La reauditoría independiente no encontró ampliación de permisos ni defecto
  en el pinning, pero confirma que el rol `BakataQaSSMRole` sigue en
  `implicitDeny` para `s3:GetObjectVersion`. El wrapper desplegado sigue siendo
  el anterior; el candidato no está desplegado. La evidencia del 05-12 registra
  ausencia de boto3 para root; el preflight SSM del 06-12 observó Python 3.12 y
  boto3 en su entorno probado, pero no invocó el wrapper, así que la paridad
  `sudo`/root no está demostrada. No se leyó el cuerpo S3, no se importó ningún
  reporte, no se cambió IAM y QA permanece sin mutación.
- El helper BIF observado `929e3fd` se mantiene offline-only: 47 pruebas BBA
  pasaron, 2 de integración Linux se omitieron en Windows y `bci fast` pasó;
  no verifica al productor, no está cableado a Lambda y no habilita Bedrock.
- Costo incremental de Bedrock, proveedor y comercio en este tramo: USD 0.
  SSM y GitHub Actions siguen sin reconciliarse. No se ejecutaron pedidos,
  cobros, publicaciones ni despachos; no se consultaron datos de
  clientes/proveedores.

## Addendum — root boto3 preflight y grant de versión única (2026-12-06)

- SSM de solo lectura `8919056d-0515-421e-b956-444a435a3105` confirmó en la
  instancia QA que `root` importa `boto3 1.34.46` y obtiene identidad
  `BakataQaSSMRole` en la cuenta autorizada `765761474007`.
- La simulación IAM, con el contexto `s3:VersionId` exacto, sigue en
  `implicitDeny` para `s3:GetObjectVersion` sobre
  `runs/qa/bba-synthetic-full-v3-20261205T053000Z/result.json`. El reporte
  existente completó 12/12 agentes, exige aprobación humana,
  `commercial_authorized=false` y `actions_taken=[]`; no se repetirá Bedrock.
  No se hizo HEAD/GET, lectura del body, cambio IAM ni mutación QA.
- El candidato `infra/bba/qa-dashboard-import-access.json` propone un grant
  temporal por clave y `s3:VersionId` exactos, solo `s3:GetObjectVersion`.
  Requiere change set revisado, simulación positiva/negativa y borrar la pila
  después de importar; no está desplegado. PR #203 sigue abierto.
- Gasto incremental Bedrock/proveedor/comercio: USD 0. El comando SSM y GitHub
  Actions no están reconciliados.

## Corte posterior a #203 — 2026-12-06T10:31Z

Esta sección supersede los estados de PR anteriores; los bloques previos se
conservan como snapshots históricos.

### Integración BBA / control

- PR #203 se integró por merge commit `65534a26664b7fbbbbd192bb554d0c7052464206`
  el 2026-12-06 a las 10:29 UTC. Full CI autoritativo `47638255038` pasó con
  `checks` y los seis lanes para el SHA revisado exacto
  `7bd02342d45fe6171a20b06d0e82c7d2655e7c48`. `bci fast` local pasó (76 pruebas)
  y `affected --plan-only` clasificó el cambio como compartido/Full CI;
  la suite BBA pasó 50 pruebas, con 2 integraciones Linux omitidas en Windows.
  JSON, `bash -n`, `--help` y `aws cloudformation validate-template` pasaron.
  El `Foundation checks` del merge SHA `65534a2` estaba `in_progress` en el
  corte (run `47638668935`).
- #199 y #202 ya estaban integrados; el segundo quedó en `3233dcb` y su Full CI
  `47634742613` pasó para `d29f28c743ece9dd15da7f5b6494628ff886f605`. La base
  de PR #203 incluía #202.
- El importador candidato usa boto3 bajo root, exige la cuenta y el ARN asumido
  `BakataQaSSMRole`, fija bucket/clave/VersionId y limita el body. El JSON CFN
  solo adjunta `s3:GetObjectVersion` al rol QA, por cuenta, clave y versión
  exactas; las pruebas fijan principal, sentencia, parámetros y patrones sin
  `/` ni comodines. La plantilla pasó validación CFN.
- SSM de solo lectura `8919056d-0515-421e-b956-444a435a3105` confirmó
  `boto3 1.34.46` bajo root y la identidad QA esperada. El rol instalado todavía
  devuelve `implicitDeny` para el objeto elegido. La simulación no adjunta la
  política candidata y permite la versión exacta (`allowed`), pero niega otra
  (`implicitDeny`); SHA-256 del documento resuelto
  `76361337e8f87bca7b4e6b3daaa8cb05503dac587cca12ecd0285a3966ec48e8`.
  El stack de acceso y ese nombre de política estaban ausentes.
- **No se desplegó** el wrapper ni la pila IAM; no hubo HEAD/GET, lectura de
  body S3, importación ni mutación QA. El reporte que se considera es el
  artefacto ya existente, fixture-only, 12/12 agentes,
  `commercial_authorized=false`, `execution_enabled=false` y sin acciones; no
  se repitió Bedrock. La UI BBA lo etiqueta sintético y limita “revisado” a una
  decisión humana, sin autorización comercial.

### Estado del embudo y PRs abiertos

- La aceptación de pagos permanece **NO-GO**: Mercado Pago 8.11.0 declara
  WooCommerce hasta 11.0.1 frente a 11.3.1; falta prueba runtime del
  reconciliador, Blocks/HPOS, callback/firma y verificar el
  `notification_url`/relay. Se trabaja una prueba offline; no se habilitó
  gateway ni se crearon pagos.
- Dropify #182 sigue draft/behind. CI anterior pasó, pero el offset de
  `startData` y la compatibilidad con la versión instalada siguen sin confirmar
  por el proveedor. Una búsqueda pública devolvió material de terceros, no
  evidencia autoritativa; no se llamó la API ni se hizo consulta de catálogo.
- #177 continúa draft con conflicto (`DIRTY`) y sin checks actuales; su
  integración BIF→BBA observada todavía no tiene contrato de productor aprobado.
  #201 y #183 son drafts/behind; #185 draft/behind. No se activó producción,
  checkout, fulfillment ni Dropi. La auditoría independiente de #177 sigue en
  curso.
- La entrega manual RC3 en producción que registra PR #183 no fue ejecutada en
  este tramo. La consulta de solo lectura de SSM
  `984622c7-22a7-4877-a50f-9f6697b226d0` devolvió `Success`, código 0; no se
  lanzó comando nuevo ni se modificó producción.

### Costos y efectos

- Cost Explorer para 2026-12-05 devolvió costos `UnblendedCost` agregados a
  toda la cuenta, suma **USD 1.1793992666** (incluye Bedrock USD 0.18186326,
  SSM USD 0.052 y otros servicios). No puede atribuirse a esta sesión ni al
  piloto BBA. La consulta del 2026-12-06 no devolvió aún datos: no se interpreta
  como USD 0. Los costos de GitHub Actions y los cargos del día siguen sin
  reconciliarse con el límite incremental de USD 50.
- En este tramo no hubo inferencias Bedrock, consultas a proveedores, pedidos,
  cobros, publicaciones ni despachos; tampoco se consultaron datos de clientes.

## Corte de seguimiento — 2026-12-06T10:39Z

- El Full CI del registro anterior terminó exitosamente: run `47639100908`,
  SHA exacto `167a0e33f7c806f56f566684ba3801f29d1504c0`. También terminó
  exitosamente el `Foundation checks` del merge `65534a2`, run `47638668935`.
- Preflight SSM de solo lectura en QA, comando
  `16b0b9f4-db9a-460c-9c73-ff9cbda7b80a`: hostname e identidad esperados
  (`BakataQaSSMRole`) confirmados. El wrapper actualmente instalado en
  `/opt/bakata-qa/bba/scripts/bba-qa-deploy.sh` tiene SHA-256
  `fca67b1c06cffed885b7c657df6192ee35d1d830f7b9bdc62424f8e8ae1e4d83`,
  modo `750`, propietario/grupo root y 28,865 bytes. No se leyó su contenido.
  El wrapper bajo `/opt/bakata-qa/candidate/scripts` está ausente o es symlink;
  el checkout candidate está en `6f4768dbb7b7136e374341c9caf03c71d11a57f8`
  y reporta 9 entradas modificadas/no rastreadas (sin mostrar sus rutas).
  Esto confirma que no hay candidato limpio listo para sustituir el wrapper.
  No se modificaron archivos, permisos ni servicios remotos.
- #201 permanece draft/dirty y basado en un head 12 commits detrás del `main`
  de ese corte. El worktree paralelo contiene una propuesta sin commit para
  probar offline el reconciliador WooCommerce con el ZIP 8.11.0 fijado por
  SHA-256 `07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989`.
  El contrato bloquea HTTP/correo, conserva plugin y gateway inactivos, usa
  pedidos/productos sintéticos de la tienda desechable y compara snapshots
  completos para rechazos. Aun si pasa, no certifica compatibilidad HPOS ni
  Blocks, ni revierte el NO-GO comercial; falta revisar, actualizar la base y
  validar el SHA final con Full CI.
- La auditoría de #177 se realizó inicialmente contra `3233dcb` y encontró
  conflictos manuales en seis superficies BIF/BBA; esa lista no es todavía un
  diagnóstico sobre el merge `65534a2`. El auditor confirmó que no encontró
  productor versionado para `bakata-bif-observed-page-v1` en aquella base,
  que el schedule versionado de BBA seguía `DISABLED` y que los controles
  efectivos son fail-closed, `execution_enabled=false` y `actions_taken=[]`.
  Se prepara una validación nueva, aislada y offline contra el main actualizado.
- Una primera invocación de preflight terminó antes de ejecutar los chequeos
  porque `set -o pipefail` no está soportado por el `/bin/sh` remoto; se corrigió
  a sintaxis POSIX y el segundo comando terminó con código 0. Ninguna de las
  dos invocaciones desplegó o mutó recursos.
- Sin importación BBA, IAM adjunto, lectura S3, inferencias, consultas a
  proveedores, cambios de QA, pedidos ni cobros. Los costos incrementales
  siguen sin atribución; no se informa un total de sesión ni se afirma gasto
  cero.

## Corte posterior a #204 — 2026-12-06T11:00Z

- PR #204 se integró como `00200c607ce060eef0366fd36f877ead6ff29fde`.
  Full CI `47639688161` pasó para el SHA exacto de PR
  `a8c3e03dd8a2a8ce180f143a3a1bd02df7654fb5`; el `Foundation checks`
  post-merge `47640218795` también pasó para `00200c6`.
- PR #169 y #174 se fusionaron a las 00:24Z como `4cb27a7` y `9dff668`.
  El comentario owner de #174
  (`issuecomment-7447777118`) fija la propuesta de esquema
  `bakata-bif-observed-page-v1`; #177 registra la decisión del consumidor
  OC-3 (`issuecomment-7447783336`). Es una decisión de contrato/diseño, no
  evidencia de que OC-5 haya publicado el productor, de que exista identidad
  autorizada de escritura ni de que hashes/recibos/continuidad se estén
  verificando. No se capturó ni transportó información observada.
- #177 sigue OPEN/DRAFT/DIRTY y sin checks para su head actual `c0508ae`.
  Full CI `47587858737` pasó para `f8ffa18`, no para ese head. La auditoría
  inicial contra `3233dcb` encontró seis conflictos; no se rebasó la rama.
  El candidato local `92395f3` comparte esquema/fixture, pero es una línea
  paralela y no incorpora la ruta S3/Lambda de #177. Sus 56 pruebas BBA
  pasaron (2 skips Linux-only) y `bci fast` pasó con Node en PATH; no tiene
  Full CI y queda fuera de `main`: el helper no autentica recibos, vincula
  digests con bytes ni valida continuidad entre páginas. No sustituye a #177.
- Como defensa independiente, una rama local añade una guardia al orquestador:
  `run_agents` rechaza `mode != synthetic` antes de resolver modelos o crear
  herramientas. Su prueba verifica cero llamadas a cliente, resolutores, runner
  y toolbox. 51 pruebas BBA pasaron con 2 skips; `bci fast`, `py_compile` y
  `diff --check` pasaron; `affected --plan-only` exige Full CI. Aún sin commit,
  PR ni Full CI.
- La consulta AWS de solo lectura confirmó `bakata-bba-qa-daily=DISABLED` y
  cero ejecuciones Step Functions `RUNNING`. El wrapper desplegado conserva el
  hash registrado en el corte 10:39Z; el wrapper candidato sigue ausente en
  `/opt/bakata-qa/candidate/scripts`, y el checkout QA conserva nueve entradas
  locales. No se sustituyó el wrapper ni se adjuntó el grant IAM. El reporte
  completo existente ya está en el panel; no se repitió ni reimportó.
- La revisión de fuentes oficiales confirma NO-GO Dropify: los sitios públicos
  de Dropi no definen `startData`/offset, orden ni condición terminal. La ficha
  oficial de WordPress lista Dropify 4.7.3, “Tested up to 6.8.13” y no declara
  WooCommerce probado; no certifica WP 7.1.5/WC 11.3.1. Los siete casos del
  flag `--zero-based-offset` en #182 son aritmética local y el workflow actual
  no ejecuta ese modo. #182 permanece draft/behind; no se consultó API ni
  catálogo. Referencias y detalle en
  `docs/intelligence-dropify-source-contract.md`.
- El test offline propuesto para Mercado Pago 8.11.0 pasó una correlación
  sintética válida y 12 rechazos con snapshots sin cambios; plugin/gateway
  inactivos, cero HTTP/correo. La rama de origen estaba 12 commits detrás y
  su trabajo sin commit no es evidencia integrable. Se está revisando y
  trasladando a un worktree limpio basado en `00200c6`; todavía faltan Full CI
  del SHA final y gates Blocks/HPOS/callback antes de cualquier aceptación
  comercial. No se creó pago.
- Sin despliegues, importación, cambios IAM, S3, Bedrock, consultas a proveedor,
  publicación, pedidos, cobros ni acceso a datos de clientes en este corte.
  Costos de GitHub Actions/AWS siguen sin atribución completa; no se afirma
  gasto incremental cero ni reconciliación del límite de USD 50.

## Corte posterior a #183 y revisiones de seguridad — 2026-12-06

- `main` quedó en `7cced815e80fa9ed5ff7d4c5dd39f38c71463342`. PR #207 se integró
  como `d9a4f52`, #185 como `0f36852` y #183 como `7cced81`. Foundation checks
  pasaron para #185 (`47646580810`) y #183 (`47647758025`). Los checks de PR
  observados para el head #183 `ef7b47f` también pasaron
  (Foundation `47647409442`, BQI `47647409431`, BTH `47647409443`, Dropify
  `47647409389`). Estos resultados no validan una operación de producción.
- Revisión estática de #185 sobre el head `81e862e` encontró riesgos altos en
  la conciliación que puede completar sin smoke verificado, falta de punteros
  durables a backup/staging tras crash y falta de vínculo independiente entre
  bytes empaquetados y el commit fuente probado. También encontró replay posible
  de una referencia antigua tras una más reciente. Sus workflows revisados son
  de solo lectura y no proporcionan un escritor de producción; no desplegar.
- Revisión estática de #183 sobre el head exacto `ef7b47f` encontró que el
  script manual `scripts/deploy-production-rc3.sh` no fija/rechaza overrides de
  Docker context/host/Compose, no hace `fsync` de backup antes del switch y
  revierte código pero no DB. Además, no valida las copias de comandos latch
  instaladas en el host y no prueba transacción completa con fallos inyectados.
  El script se integró con #183, pero permanece **NO-GO para ejecución**. Los
  checks de PR exitosos no sustituyen la revisión del objetivo ni autorización
  operativa.
- La descripción de #183 afirma un despliegue manual RC3 y cita el comando SSM
  `984622c7-22a7-4877-a50f-9f6697b226d0`; no se verificó de forma independiente.
  `aws sts get-caller-identity` falló porque el token SSO expiró; no se renovó
  ni se ejecutó otro comando remoto. El último SHA de producción confirmado por
  el operador sigue siendo `49f338d`; el estado posterior permanece
  **desconocido**, no se infiere del texto del PR.
- #177 sigue OPEN/DRAFT con head `c0508ae`, base `88ab5db` y conflicto. En su
  árbol el handler acepta páginas observadas, pasa sus campos a Bedrock y
  persiste resultado/memoria; `commercial_authorized=false` no bloquea
  inferencia. Los pins y recibos no autentican productor/bytes, no hay cadena
  entre páginas y la política declarada no concede `s3:GetObjectVersion`.
  En `main`, #205 sí bloquea modos no sintéticos en `run_agents`; si se copia el
  handler de #177, este reclama memoria antes de alcanzar esa guardia. No
  fusionar ni ejecutar el camino observado.
- #201 continúa OPEN/DRAFT en `5101db3`, detrás de `main` (`7cced81`). La
  revisión confirmó webhook opt-in y secreto omitido por defecto, pero un
  deploy ordinario aprueba checkout sandbox y el código no autentica por sí
  solo que la credencial sea de prueba. Sus checks pertenecen al head anterior;
  no habilitar ni desplegar.
- #182 sigue NO-GO por falta de contrato oficial/versionado de `startData`;
  #180 está supersedido por #185. No se hicieron consultas Dropi, pagos,
  pedidos, importaciones ni despliegues en este corte.
- Inventario de PR abiertos consultado en GitHub: #177 `DIRTY` sin checks de su
  head; #201 y #182 están `BEHIND` pero mergeable, en draft, con checks del
  head exacto exitosos (17 y 15 check runs, respectivamente; `serial_*`
  skipped). Para #182 esos resultados no resuelven el contrato/compatibilidad
  Dropify; para #201 no habilitan checkout, callback ni uso de credenciales.
  No se halló otro PR abierto específico de proveedor. Requieren sincronizar
  con `main` y revisión nueva antes de cualquier decisión.
- GitHub Actions ejecutó Full CI `47644476377` para el SHA exacto de #207 y
  Foundation post-merge `47644946234`; también corrieron gates de PR y
  Foundation posteriores. El coste de GitHub Actions/AWS no está atribuido ni
  reconciliado contra USD 50. No se hicieron inferencias Bedrock, llamadas de
  proveedor ni operaciones comerciales en este corte.
- Para este cambio documental, `python scripts/bci.py fast` pasó completo
  (76 pruebas y validaciones, incluyendo Compose) con Node `22.23.5`
  temporal, descargado desde `nodejs.org` y verificado con el SHA-256 oficial
  `4a191082e9706866830379d577d2cc8a50c776fcd9436a8d061b063ed0d9a0e3`;
  no se instaló en el sistema ni se agregó al repositorio. `affected
  --plan-only` clasificó las cuatro rutas como documentación y recomendó la
  suite advisory `offline_contracts`. `git diff --check` pasó. No se despachó
  Full CI ni se integraron estos cambios.

## Regresión de visibilidad para borrador BIF (2026-12-06)

- Rama `test/approved-draft-storefront-invisibility-2026-12-06`, commit de
  código `9f8397a` (más este registro): extiende la fixture desechable de
  borrador aprobado para verificar, mediante GET anónimo y solo a loopback,
  que el producto siga oculto en detalle/permalink y ausente de la colección
  Store API de su categoría. Se cubre la frontera borrador→escaparate sin
  publicar, agregar al carrito, crear pedidos, cobrar ni llamar proveedores.
- `python scripts/bci.py fast` pasó (76 tests y Compose); también pasó
  `py_compile` de la fixture y `git diff --check`. El host Windows no tiene
  daemon Docker ni PHP; no se ejecutó el runtime WooCommerce. Un intento de
  generar la fixture Python completa en Windows se detuvo por su dependencia
  Linux-only `fcntl`; no es un resultado de CI. `affected --plan-only` clasifica
  los cambios como compartidos y exige Full CI de seis lanes antes de integrar.
- No se despachó Full CI desde este host ni se integró el cambio. Falta la
  evidencia remota para el SHA final; mantenerlo sin merge hasta comprobar que
  la suite desechable de WooCommerce ejecuta las lecturas públicas y pasa.

## Aclaración de integración — 2026-12-06

Los cortes y estados de PR anteriores son históricos, no instrucciones vigentes de ejecución. En la base `7f241386d20d474394cb27676fe82fe635b18724`, #201 se fusionó como `6132d53b` con CI exitoso y webhook desactivado por defecto; #177 se fusionó como `7f241386` después de reducir su alcance a validación offline del contrato observado (sin Lambda/S3/Bedrock, sin alterar #205). Ver `docs/bba-observed-contract-offline-2026-12-06.md`. Las alertas de la auditoría del antiguo handler observado se conservan como evidencia de la versión revisada, no describen el código integrado. #180 se cerró tras comprobar su inclusión en #185. #182 sigue pendiente de contrato remoto. El CI anterior de #208, 47652129573, aprobó seis lanes y checks; el nuevo candidato requiere CI exacto. Ninguna integración constituye autorización de deploy, inferencia observada, publicación ni cobro. Los bloqueos operativos de BPR, pagos y procedencia siguen abiertos.
