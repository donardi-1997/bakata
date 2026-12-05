# BPR — Production Readiness

**Estado: NO-GO para promoción comercial.** Inventario de solo lectura, release
gate offline y política de conciliación por entorno implementados. No se cambió
la aplicación activa de Lightsail, DNS, WooCommerce runtime, credenciales,
backups operativos ni cuentas de proveedor. Se ejecutó una rehearsal acotada en
QA: paquete PHP inmutable, staging/pointer temporal, lock, backup del pointer,
rollback inyectado, pruebas PHP en el contenedor y smoke HTTPS read-only. No
instala el paquete en el candidate. Además, se restauró un fixture completo en
una pareja Compose desechable desde un artefacto ligado al commit, incluyendo
MariaDB, WordPress/WooCommerce, configuración sintética y código. Esta segunda
prueba no usa el backup del sitio activo ni equivale a recuperación productiva.

**Actualización de integración (2026-12-05):** PR #159/#164 y el staging
consolidado de #170 (BPR) están fusionados; #166 recuperó código y evidencia
BQI, también como código. #170 valida el overlay desde un commit inmutable en
scratch y no instala ni prueba rollback del servicio activo. Estas fusiones no
despliegan ni autorizan cambios en servicios activos. Solo QA y producción son
ambientes objetivo; el host con nombre histórico `bakata-dev-2gb` se trata
como producción, no como un ambiente Dev. Estado de PR/CI y bloqueos:
[`docs/integration-status-2026-12-05.md`](integration-status-2026-12-05.md).

La autorización histórica para cambios BPR/BBA en **QA** no habilita operaciones
de esta coordinación sobre servicios activos. Los recursos AWS de BBA son
exclusivos de BBA. Esta coordinación no ejecutó cambios en QA activo,
producción o DNS, ni cobros, anuncios, correo comercial o despachos. PR #156 se
cerró sin merge; su recuperación versionada está separada en el ya fusionado
#166. El registro original de autorización sigue limitado a su alcance y fecha.

## Inventario observado

Consulta de solo lectura del 2026-12-05 en cuenta AWS `765761474007`, región
`us-east-1`:

| Frontera | Observación | Límite |
|---|---|---|
| Lightsail | El inventario de solo lectura registró `bakata-dev-2gb` y `bakata-qa-2gb` como `running`. La decisión vigente trata el host de nombre histórico `bakata-dev-2gb` como producción. | El nombre no demuestra build desplegado ni autorización de cambio. No se consultaron volúmenes, datos ni secretos. |
| Snapshots | Está disponible `bakata-qa-recovery-20261203-1445z` para `bakata-qa-2gb` y `bakata-dev-pre-upgrade-20261125` para `bakata-dev`. | Un snapshot listado no prueba consistencia, restauración completa, RPO/RTO o correspondencia con el sitio público. No se creó, restauró ni borró snapshot. |
| DNS/dominios | La API de dominios Lightsail no devolvió dominios. Route 53 solo listó `diaglob.tech` y `adrianguerra.net`. | El propietario/registrador/zona efectiva de `bakata.store`, `www` y `dev` no está identificado por este inventario. No se leyeron records ni se cambió DNS. |
| S3 | Existe el bucket `bakata-dev-backups-765761474007-us-east-1`; también existe un bucket separado de evidencia de investigación. | Solo se consultaron nombres y fechas de creación; no se listaron prefijos ni objetos. La política y retención conocidas proceden de `docs/infrastructure.md` y deben revalidarse antes de cualquier promoción. |
| Aplicación | `compose.yaml` fija digests de WordPress y MariaDB para CI. El drill documentado usa WordPress `7.1.5` y WooCommerce `11.3.1`. | No se verificó la versión del sitio público. No inferirla de CI ni de QA. |
| CI/CD | `Foundation checks` corre en PR/main. El job histórico `deploy_dev` fue retirado en #163. #170 extiende staging offline con pins del manifiesto. Los workflows QA son manuales; `bpr-promotion.yml` solo genera un plan bloqueado. | No hay despliegue automático en push ni adaptador de promoción productiva. Ningún workflow QA/prod se invocó en esta coordinación. |
| Backups | `backup-dev.sh` usa el lock compartido, pausa WordPress para el snapshot coherente, verifica checksums y sube el manifiesto al final con SSE-S3. Se ensayó un restore completo sintético en QA con proyectos Compose separados, base, archivos, configuración y release ligado a commit; ver evidencia. | La lista de snapshots no sustituye una restauración integral del objeto remoto ni esta restauración sintética acredita recovery del sitio activo. No se leyó ni restauró ningún backup con datos reales. |
| Servicios de investigación | `bakata-research-foundation` y `bakata-research-image-publisher` figuran en la documentación operativa; son separados del storefront. | No se modificaron. No se considera que infraestructura de investigación sea preparación productiva de la tienda. |

Inventario que debe completar el propietario antes de release: correspondencia
formal host↔dominio↔entorno, responsable de cada cuenta, plugin/pasarela efectiva
por entorno, fuente de artefactos, destinos de alertas aprobados y última
restauración integrada. No inferir estos valores desde nombres históricos.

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
5. El ejecutor, cuando sea aprobado, debe adquirir un lock, repetir preflight,
   crear/verificar el backup actual y su checksum, desplegar los mismos
   artefactos, ejecutar solo smoke no mutante y hacer rollback al artefacto
   anterior si falla el deploy/smoke.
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
El allowlist incluye las pruebas BPR y las clases requeridas por la prueba de
recibo Mercado Pago (`MercadoPagoWebhookReceipt` y `ReceiptLedger`).
`run` está fijado a `ip-172-26-4-126`, `/opt/bakata-qa/candidate`, el contenedor
QA y `https://qa.bakata.store/`; rechaza otros destinos. Bajo un lock root-only,
verifica hash, crea un workspace privado fuera de `candidate`, prueba rollback
tras un fallo inyectado y luego el mismo artifact con smoke exitoso. El smoke
comprueba el challenge Basic Auth y ejecuta lint más los tests de política,
firma y recibo desde `/tmp` del contenedor QA. Mide el fingerprint Git de
`candidate` antes y después y lo exige idéntico. La rehearsal respalda/restaura **solo un pointer
efímero dentro del sandbox**; no reemplaza archivos activos, no restaura
WordPress/MariaDB y no prueba el adapter productivo. Evidencia:
`docs/evidence/bpr-qa-promotion-rehearsal-2026-12-05.json`.

Esa evidencia fue generada con el artifact del commit
`70eb19f8c5c0af5320f9e12f0cb3c607615a09eb`, antes de incluir la primitiva de
recibos en el paquete. Prueba el rollback/promoción del pointer y el smoke del
artifact anterior, pero **no valida el paquete actual de recibos**. Hace falta
repetir únicamente esta rehearsal aislada cuando vuelva el acceso SSH QA; no se
repite el backup/restore integral ya aprobado.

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

La ejecución real en QA está registrada en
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
identidad de vendedor no test y namespace de referencias productivo; QA,
staging y development requieren `sandbox` y vendedor test. No contiene IDs de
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
| Inventario de entornos | **PARTIAL** | La decisión vigente trata el host históricamente llamado `bakata-dev-2gb` como producción. El propietario debe confirmar formalmente dominio, cuenta y responsables antes de configurar una promoción. |
| Artefacto inmutable | **PARTIAL** | Contrato SHA/digest implementado; falta build/procedencia firmada y promoción conectada al mismo artefacto. |
| Preflight/lock/rollback | **PASS — sandbox QA; promoción de aplicación PARTIAL** | En QA se adquirió lock root-only, se verificó el target fingerprint y se probó rollback de un pointer efímero. También se restauró el artefacto exacto en un Compose destination desechable. No se desplegó/revirtió el contenedor activo ni se tocó `candidate`. |
| Backup/restore | **PASS — completo sintético aislado; sitio activo BLOCKED** | Restore real de DB, archivos, Compose/config sintética y artifact ligado a commit; SHA-256, `mariadb-check`, smoke WooCommerce/HTTP, cleanup y mediciones observadas en evidencia. Sin backup remoto/real, TLS/Basic Auth, RPO/RTO objetivo ni restore del sitio activo. |
| Smoke tests | **PASS — sandbox QA; post-deploy BLOCKED** | HTTPS read-only devolvió 401 con `WWW-Authenticate: Basic`; PHP 8.3.37 de QA ejecutó lint de 4 archivos y los dos contratos PHP desde `/tmp`. Ningún smoke se ejecutó después de un despliegue de aplicación. |
| Conciliación configurable | **PARTIAL** | Política y fixtures offline; no está integrada con pasarela/webhook, persistencia de lease ni Woo CRUD. |
| Seguridad de pagos | **NO-GO** | Hay políticas y verificación HMAC aisladas con fixtures; siguen pendientes callback/relay real, credencial anterior, logs sanitizados e idempotencia concurrida según BQI. |
| CI/CD producción | **NO-GO** | Existe workflow_dispatch plan-only; no tiene target, adapter, credenciales ni promoción real. Falta procedencia firmada y aprobación del destino. |
| Apertura comercial | **NO-GO** | Requiere runbook ejecutado y aprobaciones humanas/comerciales por separado. |

## Matriz de aceptación PASS / FAIL / BLOCKED

| Criterio | Estado | Evidencia / límite |
|---|---|---|
| Inventario del alcance observable | **PASS** | Evidencia de solo lectura documentada arriba; producción, DNS y datos reales no fueron inspeccionados. |
| Gate de manifiesto inmutable | **PASS** | `python -B scripts/test_bpr_release_gate.py`: 10/10 pruebas; el gate no despliega. |
| Packet manual: bytes, preflight, backup/restore, rollback y smoke read-only | **PASS — fixture** | 10 pruebas adicionales verifican SHA-256 de artefactos/evidencias, artefacto previo de rollback, preflight/restore ligados al target, smoke ligado al artifact-set, orden de fases y rollback al fallar smoke. No acredita un destino productivo real. |
| Artifact reproducible y transacción ensayada en QA | **PASS — sandbox acotado** | CI `47526475063` pasó en `70eb19f`. Artifact SHA `bdf8142670d660f930b8902254ddde1bdc36fee6f3ad1273f1a15b32923e1504` se transfirió byte por byte; dos smoke runs PHP en QA pasaron, el rollback inyectado restauró el pointer exacto y el intento exitoso conservó el SHA. Fingerprint de candidate idéntico antes/después; no se instaló el artifact en WordPress. Ver evidencia JSON. |
| Restauración completa sintética en QA | **PASS — destino desechable, no servicio activo** | Rehearsal QA commit `2650ed1a3577c574e0225125b78bc645824fd5cd`; artefacto aplicación, DB, files, config sintética e imágenes con 6 SHA-256 verificados; `mariadb-check` origen/destino; WooCommerce pendiente/options, plugins/tema/uploads y HTTP `200 OK`. RTO observado `39.709 s`, snapshot `18.270 s`, cero pérdida de las últimas mutaciones sintéticas. El fix de permisos `b923012` pasó el CI completo `47542561062`. Candidate fingerprint sin cambio, 9 dirty entries preservadas y contenedores activos idénticos; Compose/volúmenes/workspace limpiados, worktree temporal pendiente de retirar. Ver `docs/evidence/bpr-full-backup-restore-qa-2026-12-05.json`. |
| Workflow manual deshabilitado por defecto | **PASS — plan-only** | `workflow_dispatch` solo en `main`, permisos `contents: read`, sin OIDC/secretos/destino; ejecución predeterminada `false` y siempre bloqueada en esta build. |
| Política de conciliación por entorno | **PASS — policy fixture** | PHP lint y prueba funcional en el contenedor QA para el commit `46793c0`; incluye correlación determinista namespaced por entorno/modo/seller/evento, ausencia de correlación para IDs inválidos y redacción del seller. Sin llamada de proveedor, callback ni cambios de pedidos. |
| Verificación HMAC Mercado Pago | **PASS — aislado** | Test de contrato para el manifiesto documentado, freshness, alteración de `data.id`/`x-request-id`, duplicados y fallos sanitizados; secretos sintéticos, sin callback ni request real. |
| Promoción ejecutable QA→producción | **BLOCKED** | No hay identidad de producción/destino, adapter real ni procedencia firmada. El workflow genera el packet/plan y no despliega. |
| Backup/restore y rollback del servicio activo | **BLOCKED** | QA solo restauró un fixture sintético en un Compose aislado. No se validaron backup remoto íntegro, configuración TLS/Basic Auth, despliegue/rollback del container activo, datos reales, ni objetivos RPO/RTO aprobados. |
| Callback autenticado, concurrencia y recuperación BQI | **BLOCKED** | PR #156 se cerró sin merge; el código/evidencia recuperados por #166 están integrados. #171 integró un parser/receipt offline y un gate de sandbox a la recuperación existente, pero no endpoint; no habilitan relay, recuperación productiva ni aceptación concurrente end-to-end. |
| Secretos y redacción integral de logs | **BLOCKED** | Política local no serializa secretos; falta verificar rotación/invalidación y redacción en el flujo real BQI. |
| Vinculación comercial y apertura | **BLOCKED** | Requiere identidad/cuenta, privacidad, proveedor, inventario y aprobación del propietario; no se ejecutaron acciones comerciales. |
| Cambios prohibidos (producción/DNS/pagos) | **PASS** | No realizados por BPR. Los cambios de CI/staging descritos aquí son offline; no se alteraron servicios activos en esta coordinación. |

No hay una aprobación de producción implícita en los criterios PASS. El resultado
global continúa **BLOCKED / NO-GO** hasta resolver cada gate y obtener las
autorizaciones independientes indicadas.
