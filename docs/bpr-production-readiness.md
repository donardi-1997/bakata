# BPR — Production Readiness

**Estado: NO-GO para despliegue real y promoción comercial.** El release gate y
la política de conciliación son offline. Existe una rehearsal acotada del
pointer en scratch y una restauración completa sintética en Compose aislado; no
son despliegue activo, rollback del host ni restauración real. El propietario
autorizó recursos y operaciones exclusivamente QA hasta USD 50 (umbral
preventivo USD 40 y reserva USD 10), pero aún no se ha creado un canal QA ni se
ha ejecutado un backup/restore activo. No se modifica producción, DNS,
credenciales comerciales ni se reinician/recrean servicios QA. Antes del
backup activo debe acordarse la ventana con OC-2 y comprobar un restore
recuperable. Para el procedimiento seguro vigente, consulte
[`qa-production-release-runbook.md`](qa-production-release-runbook.md).

La política aprobada es **QA y producción; no hay Dev operativo**. El nombre
`bakata-dev-2gb` es histórico y se clasifica como producción por la asociación
documentada con los dominios públicos y decisión del propietario; no se debe
inferir ambiente desde el nombre de un recurso. La identidad efectiva del
perfil local se volvió a observar como `CodexAdmin` con `AdministratorAccess`;
no debe reutilizarse como identidad de deploy.

## Inventario observado

Consulta AWS de solo lectura del 2026-12-05 en `us-east-1`:

| Frontera | Observación | Límite |
|---|---|---|
| Lightsail/SSM | `bakata-dev-2gb` y `bakata-qa-2gb` están `running`, bundle `small_3_0`; QA `34.197.184.42` ↔ `mi-0a10430256ad6f22d`/`BakataQaSSMRole`; host histórico de producción ↔ `mi-03c850e1e5e8f0cc5`/`BakataDevSSMRole`. QA preflight read-only `20245e44-519e-429a-bbea-a7706344d859` y lectura de app `80b8578c-0552-44c2-b2c1-3a5649b1d560` terminaron `Success/0`. | Preflight no autoriza cambios ni demuestra restore activo. No se modificó candidate, containers, datos o servicios; OC-2 controla las transiciones activas. |
| Snapshots | Disponibles: `bakata-qa-recovery-20261203-1445z` (60 GiB) y `bakata-dev-pre-upgrade-20261125` (40 GiB). | Listado y tamaño no prueban consistencia, restore, RPO/RTO ni que el snapshot del host con nombre Dev sea un backup válido de producción. No se creó, restauró ni borró snapshot. |
| DNS/dominios | La API de dominios Lightsail no devolvió dominios. Route 53 listó `diaglob.tech` y `adrianguerra.net`; la resolución IPv4 de Bakatá está documentada desde una observación anterior. | El registrador/zona y configuración HTTP/TLS efectiva de `bakata.store`, `www` y `qa` no se validaron ahora. No se leyeron/cambiaron records. |
| S3 | El bucket histórico `bakata-dev-backups-765761474007-us-east-1` tiene versionado, SSE-S3 y bloqueo público; lifecycle solo cubre `dev/` (30 días actuales/7 no actuales). También existe `bakata-bba-qa-data-765761474007-us-east-1`, reservado a otro flujo. | No se listaron objetos. No hay destino dedicado BPR de backups QA; el owner lo autorizó, pero no se creó. No reutilizar bucket/prefijo Dev ni el de BBA. |
| BQI EC2 | `describe-stacks` devuelve `bakata-bqi-qa` inexistente. Los workflows/stack BQI EC2 del repositorio no son el QA Lightsail que está running. | No se provisionó ni ejecutó la propuesta BQI. |
| Costos agregados | Cost Explorer (UnblendedCost, 2026-11) reporta Lightsail USD 5.1414, S3 USD 0.0059, Secrets Manager USD 1.2001, SSM USD 0.3280 y Route 53 USD 1.0365, además de otros servicios. | Cargos de cuenta, no atribución por recurso. No es presupuesto completo ni autorización para crear, parar o borrar recursos. |
| Aplicación QA | Consulta remota read-only observó Nginx activo, WordPress 7.1.5, MariaDB 11.8.10 healthy con `SELECT 1`, WooCommerce 11.3.1 activo y Bakatá Core 0.8.0 activo; HTTPS sin credenciales devolvió 401. | Estado puntual, no checkout/embudo, callback, smoke post-deploy ni sitio público. No se hicieron lecturas de datos de clientes. |
| CI/CD | `ci.yml` no tiene job de despliegue QA/producción. `.github/workflows/bpr-promotion.yml` sólo produce plan manual y bloqueado. | No hay artifact handoff autenticado ni adapter BPR ejecutable. |
| IAM/CD histórico | OIDC provider GitHub existe; el trust Dev contiene `donardi-1997@306037785/bakata@1472601840`, que coincide con `owner.id`/`repository.id` devueltos por GitHub REST. El único documento custom SSM es `Bakata-DeployDev` v1; el perfil local AWS es `CodexAdmin` en la misma cuenta, no una identidad de nodo. | La diferencia observada es de formato/identidad inmutable de GitHub, no evidencia de otra cuenta. No existe documento ni rol OIDC exclusivos QA. El owner autorizó crearlos con mínimo privilegio; aún no se modificó IAM/SSM y Dev no se usará. Falta cross-check independiente OC-3. |
| Backups | `backup-dev.sh` usa el lock compartido, pausa WordPress para el snapshot coherente, verifica checksums y sube el manifiesto al final con SSE-S3. Se ensayó un restore completo sintético en QA con proyectos Compose separados, base, archivos, configuración y release ligado a commit; ver evidencia. | La lista de snapshots no sustituye una restauración integral del objeto remoto ni esta restauración sintética acredita recovery del sitio activo. No se leyó ni restauró ningún backup con datos reales. |
| Servicios de investigación | `bakata-research-foundation` y `bakata-research-image-publisher` figuran en la documentación operativa; son separados del storefront. | No se modificaron. No se considera que infraestructura de investigación sea preparación productiva de la tienda. |

Inventario pendiente antes de cualquier release: correspondencia comprobada
host↔dominio↔servicios, build activo, plugins/pasarela por entorno, owner de
backups, identidad/health de DB, destino de alertas y última restauración desde
backup remoto. No inferir esos hechos de nombres, snapshots o pruebas sintéticas.

## Incorporación de #164 y dependencias

La punta auditada de `origin/main` contiene #164 (`dd9e8c8`), su corrección
posterior #165 (`a303841`), #166 (`f74608f`), #170 (`42eafb2`), #171
(`57310a3`) y #173 (`88ab5db`). Las comprobaciones de ancestría pasaron. El
árbol incluye `MercadoPagoWebhookReceipt`, `ReceiptLedger` y
`PreferenceRecovery` con fixtures; #173 también admite timestamps firmados
canónicos en segundos o milisegundos dentro de la ventana acotada. Las suites
BPR son requeridas en `ci.yml`.
`stage_consolidated` de #170 liga el overlay a blobs del mismo commit, compara
cinco pins de código/configuración y tres pins de rollback, conserva
código/overlay por separado y falla ante conflicto con el artifact. #171
añadió el gate de aprobación de QA y regresiones del recovery de pago. El
paquete BPR de esta rama incorpora `PreferenceRecovery.php` y
`test-mp-preference-recovery.php` al lint/smoke aislado para la siguiente
rehearsal; esta extensión local aún no se ha ejecutado en el host QA. La prueba
de firma del paquete se toma del mismo commit y cubre ahora ambos formatos de
timestamp. Esto confirma incorporación e integridad de dependencias del
código, no instalación/migración de mounts ni estado actual del servicio QA.

El JSON de rehearsal BPR versionado abajo conserva el digest anterior a la
inclusión del recibo. El estado inicial de esta tarea reporta una ejecución
posterior de lint PHP y contratos de política/firma/recibo, pero sin digest/run
exactos; no se actualiza el registro antiguo ni se confunde con la evidencia
nueva. #173 agregó
[`blv-disposable-release-switch-2026-12-05.json`](evidence/blv-disposable-release-switch-2026-12-05.json):
un cambio anterior→candidato→rollback→candidato entre commits `42eafb28` y
`57310a34` en WordPress desechable, con hashes de ZIP/overlay, pedido sintético
pendiente y estado del QA activo sin cambios. Son evidencias distintas. El
switch no acredita backup/restore del sitio activo, integrity attestation
externa del ZIP, el smoke de recibos del estado inicial ni un despliegue real.
No se repite en QA activo sin coordinación de OC-2.

## Promoción QA → producción

`scripts/bpr_release_gate.py` valida un manifiesto
`bakata-bpr-promotion-v2`; `scripts/bpr_promotion.py` verifica los bytes de cada
artefacto/evidencia del paquete y produce un plan sanitizado. El contrato incluye:

1. Commit inmutable de QA y digests SHA-256 de todos los artefactos; los tags
   mutables (`latest`, ramas, versiones sin digest) se rechazan y el plan vuelve
   a calcular el hash del archivo entregado.
2. Ejecución CI exitosa sobre el mismo commit y artefactos; SBOM/procedencia
   verificadas por el proceso de release. Los checks deben referenciar digests,
   no reconstrucciones posteriores.
3. Preflight atestado y ligado por hash a un identificador opaco del destino.
   No se guarda nombre de host, URL, cuenta ni secreto en el packet.
4. Prueba reciente de restore aislado y rollback probado, ligados al mismo hash
   opaco del destino; el artefacto anterior de rollback también está en el packet
   y su contenido se verifica. La evidencia QA de smoke debe ser `mutating=false`
   y estar ligada al conjunto exacto de digests. Los archivos de evidencia deben
   estar en el packet y sus bytes coincidir con el SHA-256 declarado.
5. El contrato offline del ejecutor requiere lock, seis checks explícitos de
   preflight, backup con SHA-256 y restore verificado, smoke no mutante con
   checks de WordPress/WooCommerce/MariaDB/Bakatá Core/seguridad y rollback
   verificado del digest previo. Si rollback es ambiguo, omite la liberación
   explícita del lock; la persistencia depende del adapter y sigue sin probarse.
   Nunca restaurar una base antigua sobre operaciones de pago posteriores sin
   reconciliación y autorización.
6. Aprobaciones humanas independientes de Ingeniería, Seguridad/Operaciones y
   propietario comercial; autorización específica del cambio y ventana. El
   resultado `eligible-for-human-release-decision` no es una aprobación ni
   `GO`.
7. Postflight, monitorización/stop manual y decisión de mantener o rollback.
   Rollback revierte el artefacto, no borra historial financiero ni deshace
   pagos; validar salud y conciliar de nuevo por APIs nativas.

`.github/workflows/bpr-promotion.yml` ofrece un dispatch manual en `main` para
validar un packet comprometido y guardar el plan como artifact de corta
retención. El input de ejecución es `false` por defecto; incluso con `true`,
el runner solo registra `execution-disabled-in-this-build`. No tiene permisos
OIDC, secretos, entorno `production`, destino ni adaptador de despliegue. Las
pruebas usan un adaptador in-memory para demostrar orden de preflight, backup,
deploy, smoke no mutante y rollback; no se conectan a una tienda.

`scripts/bpr_qa_rehearsal.py package` genera un ZIP determinista y
no-sobrescribible leyendo blobs del commit Git declarado (no del working tree).
El allowlist incluye las pruebas BPR y las clases requeridas por política,
recibo Mercado Pago (`MercadoPagoWebhookReceipt`/`ReceiptLedger`) y recuperación
de preferencia aprobada (`PreferenceRecovery`).
`run` está fijado a `ip-172-26-4-126`, `/opt/bakata-qa/candidate`, el contenedor
QA y `https://qa.bakata.store/`; rechaza otros destinos. Bajo un lock root-only,
verifica hash, crea un workspace privado fuera de `candidate`, prueba rollback
tras un fallo inyectado y luego el mismo artifact con smoke exitoso. El smoke
comprueba el challenge Basic Auth y ejecuta lint más los tests de política,
firma/recibo y recovery de preferencia desde `/tmp` del contenedor QA. Mide el fingerprint Git de
`candidate` antes y después y lo exige idéntico. La rehearsal respalda/restaura **solo un pointer
efímero dentro del sandbox**; no reemplaza archivos activos, no restaura
WordPress/MariaDB y no prueba el adapter productivo. Evidencia:
`docs/evidence/bpr-qa-promotion-rehearsal-2026-12-05.json`.

El JSON registrado fue generado con el artifact del commit
`70eb19f8c5c0af5320f9e12f0cb3c607615a09eb`, antes de incluir la primitiva de
recibos. Prueba el rollback/promoción del pointer y el smoke de ese artifact,
pero **no es la evidencia de la rehearsal posterior del paquete actual**. El
estado inicial de esta tarea reporta una rehearsal posterior que incluyó lint,
firma, recibo y política; su digest/commit/run no está registrado en este JSON.
No se sobrescribe la evidencia histórica ni se presenta como despliegue/restore
activo. La ejecución actual no se repite contra el QA activo sin coordinación
con OC-2.

## Restauración integral sintética en QA

`scripts/test-backup-restore.sh` exige un árbol Git limpio y opera solo con dos
proyectos Docker de nombre único, volúmenes nombrados y sin puertos publicados.
El código de origen se extrae desde `git archive` en un workspace separado; los
permisos de lectura/travesía del código se restauran para el UID de contenedor 33,
mientras `.env` conserva modo `0600` bajo `umask 077`.
El origen sintético crea un pedido WooCommerce pendiente y un archivo de uploads;
el snapshot coherente quiesce WordPress mientras vuelca la base. El paquete de
restore incluye los blobs de la aplicación de `HEAD` (`application.tar.gz`), el
commit, IDs de imagen, configuración `.env` generada con secretos aleatorios
efímeros y los Compose files. La base, los archivos del volumen y todos los
componentes se verifican con SHA-256; `gzip`/`tar` y `mariadb-check` se validan
antes/después. El destino se reconstruye desde el paquete y se comprueban
WooCommerce CRUD, pedido/opciones, plugins, tema, uploads y HTTP interno 200.
El código instalado se monta desde el archivo del commit y no del candidate.

La ejecución aislada, iniciada desde el host QA pero usando solo proyectos
Compose desechables, está registrada en
`docs/evidence/bpr-full-backup-restore-qa-2026-12-05.json`, ligada a commit
`2650ed1a3577c574e0225125b78bc645824fd5cd`. Resultado observado: snapshot
18.270 s, RTO aislado hasta smoke 39.709 s y cero pérdida observada de las
mutaciones sintéticas incluidas. El tiempo entre última mutación y comienzo del
snapshot fue 22 ms. No hay objetivo teórico RTO/RPO fijado (`null`); estos valores
no describen servicio en vivo, intervalo de backups ni recovery de pagos reales.
El candidate mantuvo el mismo HEAD, 9 entradas dirty y fingerprint antes y
después; los dos contenedores activos conservaron sus IDs/estado. Se eliminaron
los contenedores/volúmenes Compose y el workspace temporal de la ejecución. El
worktree detached usado para ejecutar QA permanece pendiente de limpieza tras el
reinicio de sesión; solo contiene el JSON de evidencia generado, ya copiado al
repositorio. No se probó la configuración TLS/Basic Auth del host ni se importó
un backup operativo.

Por tanto, se implementó y probó el **flujo manual de packet/plan**, no la
promoción real QA→producción. Hasta que el propietario apruebe un destino y se
instale un adaptador de despliegue revisado, cada plan de esta versión incluye
`production-destination-not-configured`,
`production-deployment-adapter-not-configured` y
`execution-disabled-in-this-build`. No usarlo para desplegar.

## Política de conciliación de pago por entorno

`ReconciliationPolicy` es una decisión pura antes de cualquier escritura. Su
configuración se inyecta por entorno y rechaza claves adicionales (incluidos
campos que pudieran transportar secretos). `production` requiere `mode=live`,
identidad de vendedor no test y namespace de referencias productivo; QA y
staging requieren `sandbox` y vendedor test. La biblioteca aún acepta
`development` por compatibilidad, pero no es un destino operativo. No contiene IDs de
seller, application, payment o buyer sandbox/producción.

La política exige snapshot WooCommerce explícito (ID, referencia, moneda, total
en unidades menores, estado/paid), payment canónico autenticado y controles de
coordinación durable. Antes de devolver elegibilidad compara vendedor/modo,
importe exacto, moneda COP, referencia derivada, estado, firma autenticada,
lease y recibo idempotente. Solamente un pago `approved` consistente queda
`eligible-for-native-woocommerce-reconciliation`; la clase no muta pedidos.
La integración futura debe usar CRUD WooCommerce compatible con HPOS y el
reconciliador oficial de la pasarela, nunca SQL directo sobre tablas de pedidos.

`MercadoPagoWebhookSignature` verifica el manifiesto local `x-signature`
(HMAC-SHA256), incluyendo `data.id` normalizado, `x-request-id`, tolerancia de
timestamp y comparación en tiempo constante. `MercadoPagoWebhookReceipt` añade
una primitiva sin endpoint: verifica los mismos campos, exige ambos IDs y
reclama atómicamente un recibo namespaced por scope confiable y `x-request-id`
en `WpReceiptLedger`; devuelve solo estado y hash de correlación. Fixtures
sintéticos cubren alteraciones, expiración, reuso/rebinding de request ID,
separación de scope y escritura durable en la base desechable CI, sin guardar
secreto ni IDs crudos.

Esto **no verifica semántica de reintento del proveedor** ni prueba que
`x-request-id` sea una identidad estable de evento entre redeliveries. Un recibo
`duplicate` solo dice que ese request ID ya fue reclamado: no que el pago se
consultó o procesó. La primitiva no tiene endpoint, worker, outbox/lease,
consulta canónica ni mutación WooCommerce; una caída entre reclamar y procesar
tampoco queda recuperada por sí sola. No atribuirle entrega callback E2E ni usar
su estado para suprimir trabajo comercial. Antes de integrarla, vincular headers
y query del mismo request, confirmar contrato de retry/IDs y origen del relay,
y diseñar/reprobar procesamiento recuperable, consulta canónica y concurrencia.

El protocolo separado `SignedEvent`/`WebhookInbox`/`WpReceiptLedger` es una
referencia interna para eventos de fulfillment, no un relay comercial ni una
ruta REST. Sus fixtures comprueban alcance ligado a firma, ventana de expiración,
replay/deduplicación durable, conflicto de contenido, rotación de clave y que el
ledger no persiste el tracking/body. No encola ni ejecuta fulfillment. Esto no
sustituye la integración Mercado Pago/BQI ni autoriza reutilizar su protocolo.

Los reintentos son de **lecturas** transitorias, hasta el máximo configurado
(1–5); rechazo, discrepancia y resultados ambiguos no reintentan. Una respuesta
ambigua genera alerta para conciliación manual. Las decisiones producen códigos
de alerta y logs con solo entorno, modo, código y hashes de referencia/evento;
no guardan cuerpos, nombre/email, token ni credenciales. `correlation_id` es un
SHA-256 determinista namespaced por versión, entorno, modo, seller y event ID;
un evento idéntico en QA y producción no colisiona y un ID inválido no genera
correlación. Este valor es solo trazabilidad, no autentica el evento ni sustituye
la restricción única del ledger. El adapter real debe probar firma del webhook
con especificación oficial, consultas canónicas, CAS/lease y ledger de recibos
antes de integrar esta política.

La política y el verificador de firma no habilitan el endpoint callback, no
validan el relay de Mercado Pago ni resuelven los bloqueos de BQI. La evidencia
de PR #156 no debe tratarse como GO de producción. Siguen bloqueando release:
integración firma/relay, sanitización integral de logs, invalidación
independiente de credencial, bootstrap/restauración y concurrencia E2E. No se
harán pagos reales en este bloque.

## Runbook comercial (preparación, no ejecutado)

1. **Vinculación comercial:** el propietario elige la cuenta de vendedor
   productiva y formaliza cuenta/empresa, impuestos, moneda, tarifas y políticas
   de devolución. La vinculación se realiza en el panel oficial por una persona
   autorizada. Almacenar credenciales en el mecanismo de secretos del entorno,
   con rol temporal y rotación; nunca Git, variables de CI visibles, chat o
   logs. Verificar seller/app/environment mediante API autenticada antes de
   habilitar checkout.
2. **Webhooks:** confirmar URL canónica desde el panel oficial; validar firma,
   timestamp, tolerancia de reloj, ID de evento, HTTPS, protección de replay,
   consulta canónica, idempotencia y respuesta HTTP documentada. No aceptar
   relay no atribuido ni abrir endpoint sin autenticación. Medir redelivery y
   alertas con fixtures; mantener IPN/Basic Auth bloqueados hasta diseño
   autenticado revisado.
3. **Primera compra real:** requiere autorización separada por escrito, entorno,
   responsable, monto/producto, método y ventana. Antes: backup, inventario
   sintético, retorno/stock, seguridad, soporte y procedimiento de cancelación/
   reembolso. Después: verificar provider API y Woo CRUD/HPOS, ledger y total
   exacto; no repetir un pago incierto. No se ha autorizado ni ejecutado aquí.
4. **Dropi/proveedor:** contrato y cuenta revisados, catálogo/costo/envío/stock
   vigentes, alcance API y tasa autorizados, método seguro de credenciales,
   pedidos sintéticos sandbox y cancelación/reintento idempotentes. Sin ello:
   no consultas reales, compras, fulfillment ni despachos.
5. **Correo:** proveedor autenticado, SPF/DKIM/DMARC y dominio verificados por
   su responsable, plantillas aprobadas, opt-in/privacidad/retención, pruebas a
   buzones controlados y alerta de bounce. No enviar correos comerciales en
   esta fase.
6. **Apertura de ventas:** checklist legal/consumidor/impuestos, catálogo y
   precio aprobados, inventario, pagos/conciliación, devoluciones, despacho,
   soporte, incident response, monitorización y backup restore pasan. Solo el
   propietario declara GO comercial mediante aprobación explícita; QA/CI
   verdes no bastan.

## Matriz de readiness

| Área | Estado | Gate faltante |
|---|---|---|
| Inventario de entornos | **PARTIAL** | AWS ve dos Lightsail running y la política clasifica QA/producción; falta inspección autorizada de build/servicios activos, configuración y propietario de backups. |
| Artefacto inmutable | **PARTIAL** | ZIP first-party determinista, commit y hashes por archivo; #170 verifica staging del overlay y #173 registra ZIP/overlay de dos releases exactos. Falta provenance autenticada, publicación/retención segura y entrega automatizada del mismo digest QA→producción. |
| Preflight/lock/rollback | **PARTIAL — lease local aislado; aplicación activa NO-GO** | BPR prueba lock/rollback del pointer aislado; #173 prueba switch desechable. La nueva primitiva `bpr_durable_lease.py` valida journal durable y reconciliación en pruebas POSIX, pero no se integra con `execute_transaction`, SSM o host QA. No se desplegó/revirtió WordPress activo ni candidate. |
| Backup/restore | **PASS — restore sintético aislado; activo BLOCKED por ventana/medio** | DB, files, config sintética e imágenes con SHA; `mariadb-check`, CRUD WooCommerce, uploads y HTTP. No se restauró desde S3/backup remoto ni del servicio activo. Snapshot disponible no es prueba de consistencia. Falta OC-2, destino dedicado, autorización de ventana y RPO/RTO. |
| Smoke tests | **PASS reportado / evidencia incompleta; post-deploy BLOCKED** | El estado inicial reporta lint y política/firma/recibo sobre artifact QA ligado a commit y smoke HTTPS read-only; el JSON versionado corresponde a artifact anterior sin recibo. Esta rama amplía el próximo paquete para lint/test de `PreferenceRecovery`, aún sin ejecutar contra QA. #173 endurece el contrato de timestamp y sus fixtures CI. El contrato futuro requiere checks no mutantes separados para WP, Woo, MariaDB, Core y seguridad. No se ejecutó tras despliegue de aplicación. |
| Conciliación configurable | **PARTIAL** | Política y fixtures offline; no está integrada con pasarela/webhook, persistencia de lease ni Woo CRUD. |
| Seguridad de pagos | **NO-GO** | Hay políticas y verificación HMAC aisladas con fixtures; siguen pendientes callback/relay real, credencial anterior, logs sanitizados e idempotencia concurrida según BQI. |
| Canal QA / CI/CD producción | **NO-GO** | Workflow BPR plan-only; sin artifact handoff/provenance autenticada, SSM QA, adapter de despliegue ni Environment/rol QA. Producción no se autoriza en esta fase. |
| OIDC y privilegios mínimos | **NO-GO / trabajo autorizado pendiente** | La identidad local es administrativa. No reutilizar `BakataGitHubDeployDevRole`/`Bakata-DeployDev`; crear rol/documento QA de alcance exacto, simulación IAM y revisión OC-3 antes de activar. |
| Apertura comercial | **NO-GO** | Requiere runbook ejecutado y aprobaciones humanas/comerciales por separado. |

## Matriz de aceptación PASS / FAIL / BLOCKED

| Criterio | Estado | Evidencia / límite |
|---|---|---|
| Inventario del alcance observable | **PASS — solo lectura** | STS volvió a confirmar cuenta `765761474007`, región `us-east-1` y perfil administrativo `CodexAdmin`; AWS mapeó QA/producción histórica a managed nodes separados. SSM read-only verificó versiones/servicios QA. No se inspeccionaron objetos S3 ni datos de clientes. |
| Gate de manifiesto inmutable | **PASS** | Las pruebas de `scripts/test_bpr_release_gate.py` rechazan cambios/tags y ligan evidencia al destino; el gate no despliega. |
| Packet manual: bytes, preflight, backup/restore, rollback y smoke read-only | **PASS — fixture** | Pruebas verifican SHA-256 de artefactos/evidencias, staging privado, gates de preflight, backup restaurable, smoke por componente ligado al artifact-set, pérdida de conexión/fallos y retención del staging ante rollback ambiguo. La primitiva durable `bpr_durable_lease.py` pasa 9 pruebas POSIX locales, incluida salida abrupta, exclusión, corrupción y reconciliación; no está conectada al packet, adapter, host ni servicio real. |
| Artifact reproducible y switch ensayado | **PASS — disposable; trazabilidad BPR parcial** | Artifact SHA `bdf8142670d660f930b8902254ddde1bdc36fee6f3ad1273f1a15b32923e1504`, commit `70eb19f`: smoke PHP histórico y rollback del pointer aislado. Además, evidencia #173 registra los artifacts `dd5163…57c3`/`48b022…0400`, overlays `bdb209…7367`/`c89b74…64a6` y switch desechable entre `42eafb28` y `57310a34` (42.16 s); candidate/containers activos sin cambio. Ninguna es deploy o restore del servicio activo. La rehearsal posterior de recibos del estado inicial sigue sin JSON con digest/run exactos; el switch #173 no la sustituye. |
| Restauración completa sintética en QA | **PASS — destino desechable, no servicio activo** | Rehearsal QA commit `2650ed1a3577c574e0225125b78bc645824fd5cd`; artefacto aplicación, DB, files, config sintética e imágenes con 6 SHA-256 verificados; `mariadb-check` origen/destino; WooCommerce pendiente/options, plugins/tema/uploads y HTTP `200 OK`. RTO observado `39.709 s`, snapshot `18.270 s`, cero pérdida de las últimas mutaciones sintéticas. El fix de permisos `b923012` pasó el CI completo `47542561062`. Candidate fingerprint sin cambio, 9 dirty entries preservadas y contenedores activos idénticos; Compose/volúmenes/workspace limpiados, worktree temporal pendiente de retirar. Ver `docs/evidence/bpr-full-backup-restore-qa-2026-12-05.json`. |
| Incorporación #166/#170/#171/#173 | **PASS — CI de main y switch desechable acotado** | #166 merge `f74608f`; #170 merge `42eafb2`, CI `47564984197`; #171 merge `57310a3`; #173 merge `88ab5db`, CI `47566962581` exitoso y evidencia SSM `d33e9b7d-30ea-49cc-812d-5598fe46ed76`. El switch entre releases solo usó recursos Docker desechables; no modificó el QA activo ni acredita deploy/restore activo. |
| Workflow manual deshabilitado por defecto | **PASS — plan-only** | `workflow_dispatch` solo en `main`, permisos `contents: read`, sin OIDC/secretos/destino; ejecución predeterminada `false` y siempre bloqueada en esta build. |
| Política de conciliación por entorno | **PASS — policy fixture** | PHP lint y prueba funcional en el contenedor QA para el commit `46793c0`; incluye correlación determinista namespaced por entorno/modo/seller/evento, ausencia de correlación para IDs inválidos y redacción del seller. Sin llamada de proveedor, callback ni cambios de pedidos. |
| Verificación HMAC Mercado Pago | **PASS — aislado** | Test de contrato para el manifiesto documentado, freshness, alteración de `data.id`/`x-request-id`, duplicados y fallos sanitizados; secretos sintéticos, sin callback ni request real. |
| Promoción ejecutable QA→producción | **BLOCKED** | No hay handoff autenticado del mismo artifact, destino/preflight de producción, adapter real ni workflow de ejecución. El plan no despliega. La autorización actual cubre preparación QA, no modificación de producción. |
| Backup/restore y rollback del servicio activo | **BLOCKED — coordinación OC-2 pendiente** | QA solo restauró un fixture sintético en Compose aislado. El owner autorizó un destino dedicado y backup/restore QA dentro del presupuesto, pero aún no se crearon recursos ni se tomó backup: falta ventana OC-2. No se validaron backup remoto íntegro, despliegue/rollback del contenedor activo o RPO/RTO. |
| Callback autenticado, concurrencia y recuperación de pagos | **BLOCKED** | El código BPR no instala endpoint/worker ni integra relay, consulta canónica, recuperación durable o pruebas concurrentes end-to-end. |
| Secretos y redacción integral de logs | **BLOCKED** | Política local no serializa secretos; falta verificar rotación/invalidación y redacción en el flujo real BQI. |
| Vinculación comercial y apertura | **BLOCKED** | Requiere identidad/cuenta, privacidad, proveedor, inventario y aprobación del propietario; no se ejecutaron acciones comerciales. |
| Cambios prohibidos (producción/QA activo/DNS/pagos) | **PASS** | No se modificaron servicios/candidate QA, producción, DNS, pagos, IAM, SSM ni S3. No se creó recurso AWS en esta iteración. |

No hay una aprobación de producción implícita en los criterios PASS. El resultado
global continúa **BLOCKED / NO-GO** hasta resolver cada gate y obtener las
autorizaciones independientes indicadas.
