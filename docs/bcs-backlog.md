# BCS — Backlog persistente (Bakatá Customer Service)

Actualizado: 2026-12-09. Rama: `feat/whatsapp-customer-service`.
Este archivo es el registro durable de avance, decisiones, bloqueos y evidencias.

## Auditoría inicial

- `bakata-core` ya contiene la base conversacional en `src/WhatsApp/`:
  webhook Meta firmado (HMAC + handshake), normalización, inbox/outbox con
  deduplicación, store SQLite/MariaDB, política Colombia, catálogo/Commerce por
  CRUD WooCommerce HPOS, bandeja humana con modos `ai|human|paused`, métricas,
  atribución, privacidad (exporter/eraser/retención) y agentes con adaptadores
  OpenAI-compatible/Anthropic probados offline.
- Contratos compartidos: `services/contracts/` (hoy solo fixtures BIF).
- Control Bakatá: `docs/bakata-control.md` + `infra/ops-control/`; no existe aún
  contrato de proyección BCS.
- Infra serverless de referencia: `infra/bba/runtime.yaml` (CloudFormation).
- Skills disponibles: browser, opencode, playwright-cli, report.

## Brechas frente al objetivo BCS (priorizadas)

### P0

| ID | Brecha | Plan |
|---|---|---|
| BCS-P0-01 | Sin verificación de identidad antes de exponer datos de pedido; el número de pedido podía ser la única referencia | `IdentityVerifier` + `OrderActions::summaryAuthorized` con ≥2 factores, rate limit y auditoría sin PII |
| BCS-P0-02 | Sin proveedor Amazon Bedrock Converse; solo OpenAI-compatible/Anthropic | `Bedrock.php` (SigV4 + Converse), presupuesto, timeout, allowlist de modelo y fallback determinista |
| BCS-P0-03 | Sin decisión documentada Meta Cloud API vs AWS End User Messaging Social ni modelo de costos | ADR con precios oficiales vigentes + modelo reproducible en `scripts/bcs_cost_model.py` |
| BCS-P0-04 | Sin contrato de integración BCS → Control Bakatá | Esquema JSON versionado + proyección agregada sin PII + validador PHP |
| BCS-P0-05 | Sin backlog/registro GO/NO-GO de activación | Este archivo + `docs/bcs-go-no-go.md` |
| BCS-P0-06 | La consulta segura de pedidos no era alcanzable desde el agente | `SecureOrderLookup` cableado en `CommerceAgent`: claims explícitos, `summaryAuthorized`, negativa idéntica exista o no el pedido y rate limit |
| BCS-P0-07 | Sin recorrido E2E único de extremo a extremo | `test-bcc-journey.php`: FAQ → borrador → outbox → envío simulado → recibo → identidad/pedido → reclamo/humano → pausa/reanudación → duplicado → borrado |
| BCS-P0-08 | Configurar WhatsApp desde Bakatá no tenía flujo guiado | `MetaOnboarding`: 8 pasos con estado automático (credenciales, IDs, HTTPS) y manuales explícitos, sin valores secretos |
| BCS-P0-09 | Sin observabilidad agregada de Action Scheduler | `bakata-action-scheduler-v1`: helper PHP fijo de solo lectura, desconocido≠cero, sin hooks/args/PII; coordinación A1 #474 y A3 #475 |
| BCS-P0-10 | `policy_hold` podía mostrarse como exacto siendo cota inferior | `policy_hold_exact=false` para cotas de hooks, `true` solo en cero exacto; alineado con #493 y #474 |
| BCS-P0-11 | Sin escritor del export privado que Control ya sabe leer | `ControlProjection::exportTo` atómico 0640 sin symlinks + hook horario opt-in (`BAKATA_BCS_EXPORT_DIR`); `collect_bcs.read_export` lo consume |
| BCS-P0-12 | Nadie procesaba las colas: el webhook solo guardaba eventos, el inbox no generaba conversaciones, el outbox no se enviaba y los estados de entrega/plantilla se descartaban | `Worker` con lease con dueño (`worker:lease`), cron `bakata_bcc_worker` cada minuto: `recover` → inbox (`message`, `status`, `template_status`, `preference`) → outbox solo con `live_send` y todos los gates; fallos de `processOne` con backoff/`dead`; `settle` no degrada estados avanzados, reclamo fila a fila con revalidación previa al envío y cupo diario reservado de forma atómica por ventana (sin reembolsos cruzados), contabilidad posterior al envío aislada y correlación de acuses por intento (`test-bcc-worker`, `test-bcc-concurrency`, `test-bcc-round2-regressions`) |
| BCS-P0-13 | Remitentes solo-teléfono fallaban para siempre y la retención/borrado no cubría `meta` ni el inbox por teléfono | Teléfono sellado + hash en el inbox (nunca claro); purga de `csat_*`/`ai:cache:*` vencidos; borrado por BSUID o `phone_hash` (`test-bcc-phone-only`) |
| BCS-P0-14 | Descarga de media aceptaba `http://` y Control podía publicar sin escaneo PII | Solo `https` sin userinfo + hosts Meta; `ControlProjection::assertContract` siempre escanea PII (`test-bcc-meta`, `test-bcc-control-contract`) |

### P1

| ID | Brecha | Plan |
|---|---|---|
| BCS-P1-01 | Plano asíncrono AWS opcional no preparado | `infra/bcs/serverless.yaml` con `Activation=false`; solo SQS+DLQ, DynamoDB, Lambda, CloudWatch justificados |
| BCS-P1-02 | Recomendaciones de catálogo fundamentadas y enlaces de compra | `GroundedRecommender`: solo hechos autorizados (stock, precio, nombre), enlace únicamente en el host aprobado y máximo 3 |
| BCS-P1-03 | Métricas de conversión asistida y calidad ya existen parcialmente | Proyección Control con esos agregados (hecho) |
| BCS-P1-04 | Clasificación de reclamaciones, escalamiento, FAQ configurable | `IntentEngine` determinista, `EscalationPolicy` con cola/prioridad y auditoría sin PII, `FaqResponder` sin invención |
| BCS-P1-05 | La respuesta del agente se descartaba y no quedaba evidencia | Borrador `suggested` persistido e idempotente; `auto_reply` opt-in encola un intent service que sigue sujeto a todos los gates del Dispatcher |
| BCS-P1-06 | FAQ solo existía en código y no estaba conectado al webhook ni a administración | `FaqCatalog` durable y saneado, `FaqAgent` con fallback, sección en la bandeja con nonce y capability, cableado en el procesador de entrada |
| BCS-P1-07 | Solo existía el gate de herramientas: sin catálogo verificado ni enlaces de compra | `WooCatalogGateway` de solo lectura (CRUD), `CatalogResponder`, `CommerceAgent` y `CheckoutLinks` con host HTTPS aprobado |
| BCS-P1-16 | Sin ventana de 24 h, sin diferimiento ni tope diario; el breaker contaba errores por mensaje | Texto libre solo ≤24 h desde el último mensaje del cliente; horario cerrado y `daily_message_cap` difieren sin gastar intentos; marketing/autenticación solo plantilla; breaker solo con throttling/5xx/transporte; 131042/131045/131048 finales (`test-bcc-send-policy`) |
| BCS-P1-17 | Handoff humano sin forma de responder; ambiguos sin herramienta; sincronización de plantillas no insertaba cambios | `Operator::reply` (modo humano, ventana 24 h, idempotente, por la cola con todos los gates), panel de resolución de ambiguos auditado, botón de sync con upsert; handlers con capability + nonce (`test-bcc-operator`, `test-bcc-admin-ui`) |
| BCS-P1-18 | Prueba contra MariaDB real: la caché de IA nunca persistía (clave de 73 caracteres en `wp_bcc_meta.k varchar(64)`, rechazada en modo estricto), una excepción por deadlock podía abortar WP-Cron y el borrado tomaba locks en orden opuesto al procesamiento | Clave `ai:cache:` + 48 hex; `Worker::run` nunca lanza (reporta `errors` y dispara `bakata_bcc_worker_attention`); `eraseContact` borra primero el inbox; `scripts/bcc-mariadb-stress.php` (8 procesos: exactly-once, cap exacto, lease exclusivo, sin huérfanos) |
| BCS-P1-19 | Prueba en WordPress real: una respuesta de operador con UTF-8 inválido terminaba en fatal 500 (`JsonException`) y el fixture `test-bcc-runtime` del CI (texto libre sin mensaje previo) habría fallado con la regla de 24 h | `Operator::reply` valida UTF-8 y responde `reply_invalid`; fixture a plantilla; `scripts/test-bcc-wp-e2e.php` (wp eval) y `scripts/bcc-wp-e2e.sh` (HTTP, sesión admin real) |
| BCS-P1-20 | Al conectar el webhook en Meta real, la verificación fallaba siempre: el desafío salía JSON-codificado (`"123"`) y Meta exige el cuerpo crudo; el test HTTP había fijado las comillas como esperado | `Rest::servePlain` (filtro `rest_pre_serve_request`) sirve solo desafíos con forma de token como `text/plain`; tests `test-bcc-rest` y `bcc-wp-e2e.sh` corregidos. Meta verificó el webhook (túnel HTTPS, WordPress 7.1.5 + MariaDB 11.4) |
| BCS-P1-21 | Con mensajes reales de Meta (teléfono y BSUID a la vez) el plugin descartaba el teléfono y creaba un segundo contacto para la misma persona, partiendo historial y ventana de 24 h | `InboundProcessor::accept` conserva siempre el teléfono sellado (y su hash) cuando hay uno válido, de modo que `Store::contact` enlaza por teléfono o BSUID; `test-bcc-phone-only` sección 7. Verificado reproduciendo payloads reales del panel de Meta (mensaje entrante y aviso `failed 131031` aplicado al envío por su token de intento) |
| BCS-P1-08 | No se consumían hechos ni autorizaciones de Intelligence | `IntelligenceCatalogSource` mapea hechos observados etiquetados y solo expone el estado de autorización; `CompositeCatalogGateway` prefiere WooCommerce |
| BCS-P1-09 | Sin diagnóstico de credenciales ni runbook de sandbox Meta | `MetaSandboxReadiness` (solo nombres/booleanos), estado en bandeja y `docs/bcs-meta-sandbox.md` con secretos, webhook, plantillas y activación gradual |
| BCS-P1-10 | Bedrock tenía presupuesto y timeout, pero no cuota diaria ni circuit breaker | `AiQuota` (`ai_daily_call_cap`) y `AiCircuitBreaker` antes de cualquier llamada; fallback determinista |
| BCS-P1-11 | El agente no distinguía etapa de compra, presupuesto ni objeciones | `SalesContext` determinista: etapa, presupuesto explícito filtrado en recomendaciones y objeciones respondidas solo con hechos publicados |
| BCS-P1-12 | Sin flujo de garantías/devoluciones/retracto | `AfterSales`: clasificación con hechos autorizados, evidencia exigida, ventana conservadora y handoff humano; nunca promete monto, reemplazo ni plazo |
| BCS-P1-13 | Join `product_ref` no implementado | `AuthorizedRecommendationJoin` delega la identidad en `CustomerServiceCatalogReader::joinFact` (A2, fuente única): sin `supplier_store_id` se abstiene con `supplier-store-unbound`; nunca declara coincidencia exacta por external_id/SKU; política revalidada por fila |
| BCS-P1-14 | Sin caché de respuestas de IA | `AiCache` opcional (`ai_cache_ttl`, 0 por defecto): clave hash, TTL, nunca cachea texto con posible PII y un hit no consume cuota ni presupuesto |
| BCS-P1-15 | Sin sandbox CS ni manual del piloto | `docs/bcs-cs-sandbox-pilot.md`: sandbox aislado, configuración determinista sin Bedrock, matriz de validación, manual breve y condiciones de reactivación |

### P2

| ID | Brecha | Plan |
|---|---|---|
| BCS-P2-01 | Análisis de conversaciones y multimedia opcional | Los adaptadores existen apagados; evaluar costo/privacidad antes de activar |
| BCS-P2-02 | Contexto acotado por tokens y redacción | `ContextWindow`: mensajes recientes primero, resumen por conteos, correo/teléfono redactados, sin llamadas de red |
| BCS-P2-03 | Selección de modelo justificada | `docs/bcs-ai-model-decision.md`: Nova Lite por defecto, alternativas con precios oficiales |
| BCS-P2-04 | Multimedia opcional no integrada en la entrada | `CloudMediaIngestor`: gate antes de cualquier descarga, bytes acotados e íntegros, intérprete deshabilitado por defecto; la transcripción alimenta solo el borrador del agente, nunca se guardan bytes |
| BCS-P2-05 | Control solo tenía el contrato, sin consumidor | `scripts/bcs_control_ingest.py`: valida esquema, rechaza PII, detecta obsolescencia y resume; 6 pruebas |
| BCS-P2-06 | Análisis de conversaciones no implementado | `ConversationAnalyzer`: intenciones y reclamos agregados por periodo, sin cuerpos ni identidades |
| BCS-P2-07 | Tono, horarios y escalamiento no eran configurables | Tono validado (prompt de IA), ventana de atención configurable con valores Colombia por defecto y `faq_auto_handoff_after` editable en la bandeja |
| BCS-P2-08 | Sin bucle de aprendizaje anonimizado | `LearningLoop`: propuestas agregadas (FAQ, reclamos, CSAT, handoffs, fallback IA) con `auto_applied=false`; nunca cambia políticas |
| BCS-P2-09 | Bandeja sin etiquetas ni búsqueda avanzada | `Tags` normalizadas y acotadas, filtro por etiqueta, búsqueda por etiqueta/últimos 4/id exacta y gestión con nonce/capability |
| BCS-P2-10 | Plantillas solo en tabla, sin inventario ni restricción de uso | Inventario de solo lectura en la bandeja + `TemplateAllowlist` opcional aplicada a logística y campañas (vacía = sin restricción) |
| BCS-P2-11 | Métricas de resolución y latencia no consolidadas en Control | `metrics` opcional: `resolution_rate`, `first_response_seconds`, `csat_average`, `cost_per_resolution_minor`, `messages_per_conversation`; `null` si no hay datos |

## Decisiones arquitectónicas

1. **Canal:** Meta WhatsApp Cloud API directa (ver `docs/bcs-provider-decision.md`).
2. **Plano de ejecución MVP:** el plugin WordPress/WooCommerce ya hospedado es
   el runtime primario; AWS serverless se prepara como plano asíncrono opcional
   con `Activation=false`, sin aprovisionar nada. Justificación: WordPress es la
   fuente autorizada de pedidos/catálogo y ya paga hosting; añadir API Gateway o
   EventBridge duplicaría funciones sin necesidad demostrada.
3. **IA opcional:** reglas deterministas son el proveedor por defecto; Bedrock
   solo si `ai_external`, credenciales, presupuesto y modelo permitido están
   presentes; cualquier fallo cae a reglas.
4. **Credenciales:** nunca en Git ni en la base de datos. Solo constantes
   `wp-config`/variables de entorno; el plugin no consulta metadatos de instancia.

## Bloqueos externos

- Credenciales Meta (WABA, número, token, app secret, dominio HTTPS público):
  no existen; envío real y sincronización de plantillas permanecen apagados.
- Credenciales AWS para Bedrock: no hay gasto autorizado; se prueba con
  transporte falso y vectores SigV4 oficiales.
- Dropi: sin API directa autorizada; se usan hechos de pedido Woo/Dropify.
- Validación legal colombiana de textos/plantillas: pendiente antes de campañas.

## Registro de entregas

| Fecha | Bloque | Estado | Evidencia |
|---|---|---|---|
| 2026-12-09 | Auditoría + backlog | Hecho | este archivo |
| 2026-12-09 | BCS-P0-01 identidad de pedidos | Hecho | `test-bcc-identity.php`: número solo denegado, 2 factores, pedido ajeno, bloqueo 5 intentos, expiración, auditoría sin PII |
| 2026-12-09 | BCS-P0-02 Bedrock Converse | Hecho | `test-bcc-bedrock.php`: vector SigV4 oficial, payload Converse, presupuesto, timeout, 4xx/5xx, fallback |
| 2026-12-09 | BCS-P0-03 decisión + costos | Hecho | `docs/bcs-provider-decision.md`, `docs/bcs-cost-model.md`, `test_bcs_cost_model.py` (7 pruebas) |
| 2026-12-09 | BCS-P0-04 contrato Control | Hecho | `services/contracts/bcs/control-projection-v1.schema.json`, `test-bcc-control-contract.php` |
| 2026-12-09 | BCS-P0-05 GO/NO-GO | Hecho | `docs/bcs-go-no-go.md` |
| 2026-12-09 | BCS-P1-01 IaC inactiva | Hecho | `infra/bcs/serverless.yaml`, `test_bcs_serverless_template.py` (11 pruebas) |
| 2026-12-09 | BCS-P1-02/04 asistencia comercial | Hecho | `Assist.php` + `test-bcc-assist.php`: intenciones, reclamaciones, escalamiento, FAQ y recomendaciones fundamentadas |
| 2026-12-09 | BCS-P1-05 borrador de respuesta | Hecho | `Inbound.php` + `test-bcc-autoreply.php`: borrador idempotente, `auto_reply=false` por defecto, sin respuesta a STOP ni en modo humano |
| 2026-12-09 | BCS-P1-07 catálogo y enlaces | Hecho | `Catalog.php` + `test-bcc-catalog.php`: adaptador Woo de solo lectura, descarte de datos no verificados, enlaces solo en hosts configurados, checkout sin parámetros |
| 2026-12-09 | BCS-P2-04 multimedia | Hecho | `AgentProviders.php`/`Inbound.php` + `test-bcc-media.php`: gate previo a red, tamaño/integridad, fallo contenido y auditoría por código |
| 2026-12-09 | BCS-P2-05 consumidor Control | Hecho | `bcs_control_ingest.py` + `test_bcs_control_ingest.py`: esquema, PII, obsolescencia y resumen |
| 2026-12-10 | BCS-P0-10 exactitud de `policy_hold` | Hecho | `test-bcc-action-scheduler.php` + `test_bcs_action_scheduler_contract/transport.py`: cota marcada, indicador ≥N, cero exacto |
| 2026-12-10 | Delta de release y onboarding | Hecho | `docs/bcs-prod-release-delta-2026-12-10.md`: `ba9677ab` = digest de runtime, release git `3899853`, delta por grupo y sin migraciones |
| 2026-12-10 | Esquema catálogo v2 (A2 #510) | Hecho | `IntelligenceCatalogSource::facts` propaga `supplier_store_id` validado; fixtures demuestran join exacto solo con tienda, SKU discrepante y descarte de IDs inválidos |
| 2026-12-10 | Canal seguro de secretos Meta | Hecho | `bin/meta-readiness.php` (solo nombres/booleanos) y guía del operador sin valores por chat/GitHub/BAB |
| 2026-12-09 | BCS-P0-06 consulta segura de pedido | Hecho | `test-bcc-order-lookup.php`: sin datos antes de verificar, negativa indistinguible, 2 factores, bloqueo y expiración, agente con contexto de contacto |
| 2026-12-09 | BCS-P2-06 análisis de conversaciones | Hecho | `test-bcc-analysis.php`: agregados por intención/categoría, periodo, truncamiento, determinismo y ausencia de PII |
| 2026-12-09 | BCS-P0-04 transporte Control sin wp-cli | Hecho | `bin/bcs-control-projection.php` + `cliPayload` + colector SSM actualizado; sandbox `9d72cd`: salidas 0/3/4/5 y opción sin cambios tras leer |
| 2026-12-09 | BCS-P1-08 puente Intelligence | Hecho | `test-bcc-catalog.php`: hechos observados sin autorización implícita, fallos cerrados, Woo primary y etiqueta en la respuesta |

### Integración
- PR #375 (bloque P0 + IaC + costos): Full CI verde en `9ba12ca` (8 lanes + checks) e integrado a `main`.
- Bloque de asistencia comercial: se valida localmente y se integra mediante el siguiente PR con Full CI propio.

## Evidencia de verificación local (2026-12-09)

- 13 suites PHP BCC + WhatsApp foundation: OK (incluye las tres nuevas).
- 18 pruebas Python nuevas: OK.
- Lint PHP de 16 archivos de `src/WhatsApp`: OK.
- `bci.py fast`: los contratos nuevos pasan; fallan únicamente pruebas
  preexistentes incompatibles con Windows (symlink sin privilegio,
  `O_NOFOLLOW`, `fcntl`) y la digest CRLF local. La digest del manifiesto se
  verificó contra los bytes LF que almacena Git (los mismos de CI): topología
  `foundation-eight-v2` y digest de workflow OK.
- Full CI es obligatorio antes de integrar (ejecutarlo con `bci.py full`).
