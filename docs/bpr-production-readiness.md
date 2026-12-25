# BPR — Production Readiness

> **Producción cambió.** Los datos vigentes del servidor están en [production.md](production.md): es `bakata-prod-4gb`. `bakata-dev-2gb` fue eliminado; donde este documento lo llame producción, es historia.

**Estado: NO-GO para despliegue real y promoción comercial.** El release gate y
la política de conciliación son offline. Existe una rehearsal acotada del
pointer en scratch y una restauración completa sintética en Compose aislado; no
son despliegue activo, rollback del host ni restauración real. Este trabajo
mantiene el inventario en solo lectura: no cambia código/configuración en
Lightsail, DNS, base de datos, credenciales, backups reales o proveedor; tampoco
reinicia/recrea los servicios QA activos. Para el procedimiento seguro vigente,
consulte [`qa-production-release-runbook.md`](qa-production-release-runbook.md).

La política aprobada es **QA y producción; no hay Dev operativo**. El nombre
`bakata-dev-2gb` es histórico y se clasifica como producción por la asociación
documentada con los dominios públicos y decisión del propietario; no se debe
inferir ambiente desde el nombre de un recurso. La identidad efectiva del
build/servicios que corren en los hosts no se ha comprobado.

## Inventario observado

Consulta AWS de solo lectura del 2026-12-05 en `us-east-1`:

| Frontera | Observación | Límite |
|---|---|---|
| Lightsail | `bakata-dev-2gb` y `bakata-qa-2gb` están `running`, ambos bundle `small_3_0`; IPs observadas `98.86.5.107` y `34.197.184.42`. La política owner-approved clasifica el primero como producción histórica y el segundo como QA. BLV-01 documenta sin revalidación por este trabajo candidate `6f4768d`, nueve entradas locales, WordPress/MariaDB running y HTTPS 401. | AWS no demuestra rol de aplicación, build, dominio/rutas, servicios o autorización. No se consultaron volúmenes, datos, secretos ni logs del host. No tocar candidate; OC-2 controla pruebas. |
| Snapshots | Disponibles: `bakata-qa-recovery-20261203-1445z` (60 GiB) y `bakata-dev-pre-upgrade-20261125` (40 GiB). | Listado y tamaño no prueban consistencia, restore, RPO/RTO ni que el snapshot del host con nombre Dev sea un backup válido de producción. No se creó, restauró ni borró snapshot. |
| DNS/dominios | La API de dominios Lightsail no devolvió dominios. Route 53 listó `diaglob.tech` y `adrianguerra.net`; la resolución IPv4 de Bakatá está documentada desde una observación anterior. | El registrador/zona y configuración HTTP/TLS efectiva de `bakata.store`, `www` y `qa` no se validaron ahora. No se leyeron/cambiaron records. |
| S3 | `bakata-dev-backups-765761474007-us-east-1`: versionado, SSE-S3 y bloqueo público completos; retención `dev/` 30 días actuales/7 no actuales; métrica StandardStorage 738,488,655 bytes al 2026-12-04. | No se listaron objetos, claves ni versiones ni se verificó checksum/restauración de backup alguno. El nombre/prefijo Dev no prueba el ambiente al que corresponde. |
| BQI EC2 | `describe-stacks` devuelve `bakata-bqi-qa` inexistente. Los workflows/stack BQI EC2 del repositorio no son el QA Lightsail que está running. | No se provisionó ni ejecutó la propuesta BQI. |
| Costos agregados | Cost Explorer (UnblendedCost, 2026-11) reporta Lightsail USD 5.1414, S3 USD 0.0059, Secrets Manager USD 1.2001, SSM USD 0.3280 y Route 53 USD 1.0365, además de otros servicios. | Cargos de cuenta, no atribución por recurso. No es presupuesto completo ni autorización para crear, parar o borrar recursos. |
| Aplicación | `compose.yaml` fija digests de WordPress y MariaDB para CI. El drill documentado usa WordPress `7.1.5` y WooCommerce `11.3.1`. | No se verificó la versión del sitio público. No inferirla de CI, Dev o QA. |
| CI/CD | `ci.yml` no tiene job de despliegue ni permiso OIDC. #185 integró publisher/verificador run-bound, consumidor QA **plan-only** y puente opt-in para rehearsal Docker local; API `actions:read`/`contents:read`, artifacts de 7 días. #183 añadió un script manual de release RC3 separado. | Los workflows de handoff no son adapter del host QA ni despliegan. No son SLSA/Sigstore y no prueban un destino activo. El script manual de #183 tiene bloqueos de destino/backup/rollback listados en el addendum; no ejecutarlo. |
| IAM/CD histórico | `BakataGitHubDeployDevRole` y `Bakata-DeployDev` permanecen en AWS; role trust OIDC a `main`, policy de `SendCommand` limitada al documento/managed instance antiguos y `GetCommandInvocation` con `Resource: *` en `us-east-1`; SSM document `Active`, v1. | No hay job CI que lo invoque, pero la autoridad potencial persiste. No se modificó/revocó IAM ni se invocó SSM. Requiere decisión y revisión owner/security separadas. |
| Backups | El script histórico `scripts/backup-dev.sh` describe snapshot coherente, checksum y upload; referencias a `bakata-dev-2gb`/config `dev` hacen ambiguo su target. Su instalación, wrapper/timer, permisos y correspondencia con el bucket no se verificaron. El restore Compose sintético está documentado aparte. | No ejecutar, deshabilitar ni cambiar el script hasta que owner/operator identifique target y verifique una ruta de backup de producción; no confiar en él como backup remoto restaurable. No se leyeron/restauraron objetos reales ni se alteró S3. |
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
paquete BPR revisado en el head `ef7b47f` de #183 incorpora
`PreferenceRecovery.php` y
`test-mp-preference-recovery.php` al lint/smoke aislado para la siguiente
rehearsal; esta extensión local aún no se ha ejecutado en el host QA. La prueba
de firma del paquete se toma del mismo commit y cubre ahora ambos formatos de
timestamp. Esto confirma incorporación e integridad de dependencias del
código, no instalación/migración de mounts ni estado actual del servicio QA.

El JSON de rehearsal BPR versionado abajo conserva el digest anterior a la
inclusión del recibo. La rehearsal ampliada informada en #164 está registrada
separadamente en
[`bpr-qa-expanded-package-rehearsal-2026-12-05.json`](evidence/bpr-qa-expanded-package-rehearsal-2026-12-05.json):
artifact del commit `540e793bedbb3572a3141017f691ff5e7a763542`,
SHA-256 `2ba1fa5c377fe654a735e282d0794ee6a088149b0a47be54cd9a6d74bf5fa394`,
seis archivos PHP lintados por corrida, política/firma/recibo correctos y
rollback/promoción del mismo artifact sobre pointer aislado. El candidate quedó
sin cambios; el JSON es un reporte operativo sanitizado, no una attestation
criptográfica. La prueba confirma integración del recibo y su paquete, no
instalación activa ni restore del sitio. #173 agregó
[`blv-disposable-release-switch-2026-12-05.json`](evidence/blv-disposable-release-switch-2026-12-05.json):
un cambio anterior→candidato→rollback→candidato entre commits `42eafb28` y
`57310a34` en WordPress desechable, con hashes de ZIP/overlay, pedido sintético
pendiente y estado del QA activo sin cambios. Son evidencias distintas. El
switch no acredita backup/restore del sitio activo, integrity attestation
externa del ZIP ni un despliegue real. No se repite en QA activo sin coordinación
de OC-2.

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
    preflight, fingerprint del estado observado, backup con SHA-256/restore
    verificado ligado al mismo fingerprint, smoke no mutante con checks de
    WordPress/WooCommerce/MariaDB/Bakatá Core/seguridad y rollback verificado
    del digest y fingerprint previos. Un journal POSIX target-scoped conserva
    leases interrumpidos y bloquea reintentos hasta reconciliación explícita.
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

#185 integró dos workflows BPR separados, sin modificar `ci.yml`: el
publisher recibe un SHA ya integrado en main, comprueba el run CI más reciente
con seis lanes y `checks` en éxito, construye el ZIP desde blobs y lo sube con
provenance run/attempt-bound; `workflow_run` descarga y valida automáticamente
el artifact exacto vía API de GitHub y publica un receipt, sin transporte
manual de JSON/ZIP. Ambos usan solo `actions:read` y `contents:read`, sin OIDC
ni autoridad de despliegue. Es procedencia autenticada por GitHub API, no
attestación criptográfica; artifacts expiran en 7 días. Los checks de PR y
Foundation no prueban por sí solos una ejecución real del handoff ni instalan,
respaldan o prueban QA/producción.

`execute_transaction` ahora exige que se inyecten un `DurableLeaseStore`
target-scoped y un `run_ref` único por intento. Bajo el lock del adapter,
preflight observa una huella SHA-256; el backup debe acreditar que captura esa
misma huella; smoke y rollback confirman respectivamente las huellas candidata
y previa. La transacción reclama el lease durable tras backup verificado,
registra checkpoints y verifica de nuevo el staging antes/después de deploy.
Si rollback o su verificación quedan ambiguos, una ruta conserva el journal
activo y el staging exacto read-only; libera el lock transitorio del adapter
porque el journal durable bloquea nuevas ejecuciones. Una falla tras reclamar
el lease y antes de iniciar deploy también queda en estado activo para
reconciliación. La revisión exacta de #185 encontró que otra ruta de
reconciliación puede completar el lease sin smoke verificado y que el journal
no persiste todos los punteros necesarios tras crash; no asumir estos invariantes
hasta resolver los bloqueos del addendum. Las pruebas son fixtures POSIX, no un
adapter real ni un lease instalado en QA; el workflow de promoción continúa
plan-only.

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

El JSON anterior fue generado con el artifact del commit
`70eb19f8c5c0af5320f9e12f0cb3c607615a09eb`, antes de incluir recibos; se
conserva como evidencia histórica y no se presenta como rehearsal del artifact
ampliado ni como despliegue/restore activo.

## Restauración integral sintética (sin tocar QA activo)

`scripts/test-backup-restore.sh` exige un árbol Git limpio y opera solo con dos
proyectos Docker de nombre único, volúmenes nombrados y sin puertos publicados.
El ensayo local requiere Linux, Docker local y `flock`; Windows/MSYS/Cygwin se
rechazan hasta verificar privacidad ACL y exclusión mutua equivalentes. También
requiere acceso al lock canónico `/run/lock/bakata-deploy.lock`; CI lo provisiona
solo en su runner descartable.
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
| Artefacto inmutable | **PARTIAL — handoff read-only integrado; sin consumer de deploy** | #185 integró publisher/verificador run-bound y consumidor QA plan-only. Usan permisos read-only, no son attestation criptográfica y no prueban un destino activo. #183 añadió aparte un script manual de producción, sujeto a los bloqueos documentados al final; su presencia no autoriza ejecución. |
| Preflight/lock/rollback | **PASS — contrato fixture; journal POSIX; aplicación activa NO-GO** | El nuevo `bpr_qa_fixture_adapter.py` recorre preflight, restore de bytes sintéticos en copia aislada, smoke por huellas y rollback de aplicación en memoria; rechaza drift/configuración y no restaura DB activa. La transacción BPR y el journal POSIX siguen siendo contratos fixture. #173 y `bpr_qa_docker_switch.py` prueban por separado lifecycle disposable. No hay adapter host conectado, journal instalado en QA ni deploy/rollback de WordPress activo. El preflight QA read-only siempre bloquea instalación. |
| Backup/restore | **PASS — restore sintético aislado; servicio activo BLOCKED** | DB, files, config sintética e imágenes con SHA; `mariadb-check`, CRUD WooCommerce, uploads y HTTP; evidencia observada. El adapter deberá declarar backup fresco y `restore_status=pass`. No restauró desde S3/backup remoto ni servicio activo. No hay RPO/RTO aprobados. |
| Smoke tests | **PASS — rehearsal ampliada; post-deploy BLOCKED** | El reporte sanitizado de #164 liga artifact de 7 miembros/digest a commit; dos corridas en sandbox pasaron seis lint PHP, política/firma/recibo y HTTPS `401` + Basic. #173 endurece el contrato de timestamp y sus fixtures CI. No se ejecutó tras despliegue de aplicación; las versiones/runtime del host activo no están atestados. |
| Conciliación configurable | **PARTIAL** | Política y fixtures offline; no está integrada con pasarela/webhook, persistencia de lease ni Woo CRUD. |
| Seguridad de pagos | **NO-GO** | Hay políticas y verificación HMAC aisladas con fixtures; siguen pendientes callback/relay real, credencial anterior, logs sanitizados e idempotencia concurrida según BQI. |
| CI/CD producción | **NO-GO** | El workflow de promoción permanece plan-only y los workflows de handoff son read-only. Aunque #183 integró un script manual de producción, faltan controles de target/Compose, durabilidad de backup, reversión de DB y pruebas transaccionales; no ejecutarlo. No hay consumer CI de producción ni se ha verificado el estado del host. |
| OIDC y privilegios mínimos | **NO-GO / remediación pendiente** | `BakataGitHubDeployDevRole` y `Bakata-DeployDev` siguen activos aunque `ci.yml` ya no los invoca. Revisión/revocación/contención requiere aprobación AWS separada. |
| Apertura comercial | **NO-GO** | Requiere runbook ejecutado y aprobaciones humanas/comerciales por separado. |

## Matriz de aceptación PASS / FAIL / BLOCKED

| Criterio | Estado | Evidencia / límite |
|---|---|---|
| Inventario del alcance observable | **PASS — solo lectura** | AWS CLI confirmó estado/nombre de Lightsail, snapshots, controles S3, tamaño métrico agregado, ausencia de stack BQI EC2 y costos agregados; no se inspeccionaron aplicación/DNS/data real. |
| Gate de manifiesto inmutable | **PASS** | Las pruebas de `scripts/test_bpr_release_gate.py` rechazan cambios/tags y ligan evidencia al destino; el gate no despliega. |
| Packet manual: bytes, preflight, backup/restore, rollback y smoke read-only | **PASS — fixture** | Pruebas verifican hashes, staging privado, seis gates, fingerprint preflight/backup concordante, smoke/rollback por digest, fallos parciales/corrupción/pérdida de conexión y journal target-scoped POSIX. Rollback ambiguo conserva journal activo y staging read-only; no demuestra adapter ni target real. |
| Lifecycle QA adapter con restore/rollback | **PASS — solo in-memory fixture** | `test_bpr_qa_fixture_adapter.py` recorre preflight→backup→restore aislado de cuatro componentes sintéticos→switch→smoke simulado→rollback de aplicación. Rechaza config/digest/DB drift/conexión perdida/rollback ambiguo; valida que ninguna operación toca target live ni restaura DB durante rollback. No es ejecución de WordPress/MariaDB ni evidencia operativa. |
| Runtime QA Docker local | **PASS — solo local desechable; no consumer** | Evidencia [`bpr-local-docker-rehearsal-2026-12-06.json`](evidence/bpr-local-docker-rehearsal-2026-12-06.json): delta first-party `5ef32ff`→`d6aa5f5`, artifact/runtime ligados por SHA, smoke WP/Woo/MariaDB/Core, 64 tablas y volumen WP restaurados en red/volúmenes separados, switch→rollback de aplicación→switch. Imágenes y WooCommerce fijados por digest; scope limpio. ZIPs locales sin receipt del handoff GitHub. No QA activo, AWS, producción, restore remoto ni rollback de DB. |
| Artifact reproducible y switch ensayado | **PARTIAL — package/rehearsal PASS; handoff sin target activo** | Artifact BPR ampliado SHA `2ba1fa…fa394`, commit `540e793`: lint/política/firma/recibo y rollback/promoción del pointer aislado; ver JSON de rehearsal ampliada. #173 también registra ZIP/overlay de dos releases y switch desechable (42.16 s). #185 integró publisher/verificador run-bound y consumidor QA plan-only, sin attestation criptográfica ni consumer de deploy. #183 añadió un script manual, pero no evidencia de despliegue verificado; no son restore del servicio activo. |
| Restauración completa sintética en QA | **PASS — destino desechable, no servicio activo** | Rehearsal QA commit `2650ed1a3577c574e0225125b78bc645824fd5cd`; artefacto aplicación, DB, files, config sintética e imágenes con 6 SHA-256 verificados; `mariadb-check` origen/destino; WooCommerce pendiente/options, plugins/tema/uploads y HTTP `200 OK`. RTO observado `39.709 s`, snapshot `18.270 s`, cero pérdida de las últimas mutaciones sintéticas. El fix de permisos `b923012` pasó el CI completo `47542561062`. Candidate fingerprint sin cambio, 9 dirty entries preservadas y contenedores activos idénticos; Compose/volúmenes/workspace limpiados, worktree temporal pendiente de retirar. Ver `docs/evidence/bpr-full-backup-restore-qa-2026-12-05.json`. |
| Incorporación #166/#170/#171/#173 | **PASS — CI de main y switch desechable acotado** | #166 merge `f74608f`; #170 merge `42eafb2`, CI `47564984197`; #171 merge `57310a3`; #173 merge `88ab5db`, CI `47566962581` exitoso y evidencia SSM `d33e9b7d-30ea-49cc-812d-5598fe46ed76`. El switch entre releases solo usó recursos Docker desechables; no modificó el QA activo ni acredita deploy/restore activo. |
| Workflow de promoción manual | **PASS — workflow plan-only; script standalone separado** | Promoción sigue `workflow_dispatch`, `contents: read`, sin OIDC/secretos/destino; ejecución predeterminada `false`. El publisher separado acepta solo commits ancestros de `main` con Full CI exacto exitoso y permisos read-only; no despliega. El script `deploy-production-rc3.sh` de #183 no está protegido por ese plan-only y mantiene NO-GO independiente. |
| Política de conciliación por entorno | **PASS — policy fixture** | PHP lint y prueba funcional en el contenedor QA para el commit `46793c0`; incluye correlación determinista namespaced por entorno/modo/seller/evento, ausencia de correlación para IDs inválidos y redacción del seller. Sin llamada de proveedor, callback ni cambios de pedidos. |
| Verificación HMAC Mercado Pago | **PASS — aislado** | Test de contrato para el manifiesto documentado, freshness, alteración de `data.id`/`x-request-id`, duplicados y fallos sanitizados; secretos sintéticos, sin callback ni request real. |
| Promoción ejecutable QA→producción | **BLOCKED** | La cadena de handoff y el consumer QA plan-only usan API autenticada; no hay workflow consumer de producción y no se ha verificado un destino aprobado. El script manual #183 es independiente y mantiene NO-GO. La protección de `bpr-qa-review` tampoco está verificada. No es attestation criptográfica; el workflow plan-only no despliega y el lease POSIX es solo primitiva/contrato fixture. |
| Backup/restore y rollback del servicio activo | **BLOCKED** | QA solo restauró un fixture sintético en un Compose aislado. No se validaron backup remoto íntegro, configuración TLS/Basic Auth, despliegue/rollback del container activo, datos reales, ni objetivos RPO/RTO aprobados. |
| Callback autenticado, concurrencia y recuperación de pagos | **BLOCKED** | El código BPR no instala endpoint/worker ni integra relay, consulta canónica, recuperación durable o pruebas concurrentes end-to-end. |
| Secretos y redacción integral de logs | **BLOCKED** | Política local no serializa secretos; falta verificar rotación/invalidación y redacción en el flujo real BQI. |
| Vinculación comercial y apertura | **BLOCKED** | Requiere identidad/cuenta, privacidad, proveedor, inventario y aprobación del propietario; no se ejecutaron acciones comerciales. |
| Cambios prohibidos (producción/QA activo/DNS/pagos) | **PASS** | No se modificaron servicios, candidate, datos, DNS, pagos ni recursos AWS. |

No hay una aprobación de producción implícita en los criterios PASS. El resultado
global continúa **BLOCKED / NO-GO** hasta resolver cada gate y obtener las
autorizaciones independientes indicadas.

## Addendum — estado tras #185/#183 y revisión estática (2026-12-06)

- PR #185 se integró como `0f3685232d8c55c303362e223c2c335bd0280a6b`;
  Foundation `47646253420` pasó para su head `81e862e` y el post-merge
  `47646580810` pasó para ese merge SHA. Revisión estática de ese head encontró:
  (1) reconciliación capaz de completar el lease sin smoke verificado;
  (2) falta de referencias durables a backup/staging para recuperar tras crash;
  (3) el verifier no compara los bytes empaquetados contra blobs del commit
  fuente aprobado; y (4) replay de una referencia antigua tras una más reciente.
  Los workflows revisados son read-only y no tienen OIDC/escritor productivo;
  los riesgos bloquean cualquier consumer o uso operacional futuro.
- PR #183 se integró como `7cced815e80fa9ed5ff7d4c5dd39f38c71463342`.
  Foundation `47647409442`, BQI `47647409431`, BTH `47647409443` y Dropify
  `47647409389` pasaron para el head `ef7b47f`; Foundation post-merge
  `47647758025` pasó para `7cced81`. Estos son resultados CI, no autorización
  ni prueba de operación productiva.
- La revisión exacta de `scripts/deploy-production-rc3.sh` encontró que no fija
  ni rechaza overrides de Docker host/context/Compose; el backup se verifica
  pero no se sincroniza durablemente antes del switch; rollback revierte código
  pero no DB; el adapter no verifica que los comandos latch instalados en el
  host coincidan con el checkout; y falta fault-injection de la transacción
  completa. Mantener este script **NO-GO para ejecución** aunque los checks de
  PR pasaran.
- El cuerpo de #183 afirma que RC3 se desplegó y cita el comando SSM
  `984622c7-22a7-4877-a50f-9f6697b226d0`; esta revisión no lo verifica. AWS SSO
  estaba expirado y no se renovó ni se emitió otro comando remoto. El último
  SHA productivo confirmado por el operador sigue siendo `49f338d`; el estado
  posterior queda desconocido.
- No se ejecutaron el script, publisher, handoff, consumer ni workflow de
  promoción desde esta revisión; no hubo cambios AWS, DNS, IAM, QA activo,
  producción, pedidos o pagos. El presupuesto de CI y AWS continúa sin
  reconciliación atribuible.
