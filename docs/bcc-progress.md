# Bakatá Conversational Commerce — avance BCC-01..11

Estado: implementación offline, segura por defecto, sin credenciales Meta/Dropi y sin efectos comerciales reales.

| Bloque | Estado | Evidencia | Pendientes/bloqueos |
|---|---|---|---|
| BCC-01 | Implementado | `Contracts`, `DryRun`, `Config`, gates, runtime y configuración administrativa segura | Activación comercial requiere autorización explícita |
| BCC-02 | Implementado y probado con fixtures | `Meta.php` + `Inbound.php`: Cloud API oficial, firma, handshake, BSUID, estados, preferencias, media y endpoint REST | Credenciales y webhook público faltantes por diseño |
| BCC-03 | Implementado | `Store.php`: SQLite/PDO + `$wpdb`, migración v1, tablas, inbox/outbox, locks, dedup y auditoría; pruebas MariaDB runtime | Sin pendientes de código conocidos |
| BCC-04 | Implementado offline | `Policy.php`: consentimiento, STOP/BAJA, supresión, horario Colombia, frecuencia, catálogo de plantillas | Validación legal final; sincronización requiere WABA |
| BCC-05 | Implementado en simulación | `Commerce.php`: `WooOrderGateway` por CRUD/HPOS, COD, cancelación y validaciones | Activación `order_writes` requiere autorización explícita |
| BCC-06 | Implementado | Bandeja bajo Intelligence, historial, búsqueda/filtros, transferencia IA/humano, asignación, estado/configuración y capability | Sin pendientes de código conocidos |
| BCC-07 | Implementado seguro por defecto | Reglas, herramientas controladas, contexto, guard de prompt injection, adaptadores OpenAI-compatible/Anthropic y audio/imagen mock-testados | Proveedores externos permanecen apagados hasta autorización |
| BCC-08 | Implementado en planificación | Estados autorizados dispatched/incident/delivered/assistance generan intents utility aprobados, deduplicados y listos para Meta | Dropi directo no autorizado; usa hechos Woo/Dropify |
| BCC-09 | Implementado; envío apagado | Permiso en compra, registro y cuenta; sección Campañas; envío por tandas detrás de las respuestas a clientes; carrito, cross-sell, loyalty y reviews con consentimiento | `live_send` y `campaigns` siguen apagados; falta la validación legal de textos |
| BCC-10 | Implementado | Mensajes/costo, agente/handoff, atribución, recuperación, contribución, desconocidos de rentabilidad, panel y proyección Intelligence minimizada | Rentabilidad final espera COGS/reembolsos/fees/ad spend reales |
| BCC-11 | Implementado | kill switch, Vault/auditoría/budget/breaker, exporter/eraser WP, retención cron, health alerts, runtime y pruebas E2E | Activación externa requiere revisión operativa |

## Confirmación COD: guardas conservadoras — 2026-12-06

`confirmCod()` verifica ahora que el método real de Woo sea COD. No se habilita
el salto a `processing`: un pedido COD sigue sin recaudo y ese estado puede
disparar fulfillment. Hasta aprobar las reglas de recaudo/contabilidad y
despacho, el adaptador HPOS lo rechaza. Los claims COD distinguen `simulated`,
`in_progress` y `completed`: una repetición concurrente en curso no responde
éxito aunque `processing` ya sea visible mientras la llamada propietaria no
retorne; solo esa llamada completa el claim después de releer el estado. Fallos
comprobados por la propia llamada con estado intacto permiten retry. Una
lectura incierta o un evento legacy sin detalle conserva el bloqueo para
conciliación manual; no se libera por antigüedad ni se asume que un proceso
terminó. Las pruebas usan órdenes Woo desechables y verifican COD/no-COD,
repetición concurrente con estado objetivo ya visible, evento legacy, cierre
por lectura incierta, estado pendiente/no pagado, finalización idempotente y
retry comprobado. El adaptador HPOS sigue bloqueando el salto COD a `processing`;
las pruebas no habilitan pedidos, pagos, fulfillment ni Dropi reales.

## Reglas de seguridad verificadas

- `live_send`, `campaigns`, `order_writes`, AI externo y media AI están apagados por defecto.
- Un timeout de Meta se marca `ambiguous`; no se reintenta ciegamente.
- Los identificadores preferidos son BSUID y hash HMAC; el teléfono solo queda cifrado para resolver un envío.
- Todas las entradas de webhook se autentican antes de normalizarse; los payloads tienen límite de 3 MiB.
- Los datos personales se omiten de la auditoría.
- El precio base Dropi no se interpreta como costo de adquisición.

## Pruebas locales actuales

En PHP 8.3 aislado pasan todos los `test-bcc-*.php`, incluido `test-bcc-agent-media.php` y `test-bcc-logistics-marketing-metrics.php`; lint de `src/WhatsApp/*.php` pasa. Son fixtures sintéticos, sin envíos, campañas externas ni datos personales reales.

`test-bcc-runtime.php` también pasa sobre WordPress + MariaDB + WooCommerce reales en Docker. Además de webhook, colas, privacidad, carrito y Woo CRUD/HPOS, cubre hooks nativos exporter/eraser, cron de retención/salud/Intelligence, alertas, intent logístico utility, campaña programada consentida y publicación agregada sin PII. La QA de navegador confirmó historial y asignación, configuración segura, 5 KPIs, rendimiento/atribución y ausencia de teléfono completo; un suscriptor recibe “Sorry, you are not allowed to access this page”.

El borrado de privacidad elimina también asociaciones de conversaciones, consentimientos, outbox, atribuciones y eventos logísticos; los carritos quedan desvinculados. Los payloads de `inbox` se eliminan por BSUID exacto (nunca por subcadena) y el resto permanece hasta su retención. `test-bcc-privacy-retention.php` cubre esta garantía y la retención ampliada.

La solicitud de cancelación de pedido por BCC solo procede sobre pedidos no pagados y no cancelables por estado; un pedido pagado exige revisión de reembolso. El claim durable se crea antes de escribir, se completa únicamente tras verificar el estado y se libera solo ante un fallo conocido. Una lectura incierta conserva el claim y no se reintenta automáticamente. `test-bcc-commerce.php` cubre estos casos, incluidos conflictos de clave de deduplicación.

## Bloqueos externos documentados

- **Meta:** faltan WABA, número, access token, app secret y dominio HTTPS público. Por presupuesto USD 0 no se verifican envíos reales ni callbacks desde Meta; `live_send` continúa apagado. El adapter, firma y webhook se prueban con fixtures firmados.
- **Plantillas Meta:** crear/sincronizar plantillas reales requiere WABA y revisión de Meta. El catálogo y API están implementados, pero no se envía ninguna solicitud sin credenciales.
- **Dropi/Dropify:** no existe API Dropi directa autorizada. BCC solo consulta el pedido Woo/HPOS y metadatos producidos por la integración Dropify existente. No despacha ni modifica pedidos en Dropi.
- **IA y media:** proveedor externo, transcripción e interpretación permanecen apagados (`ai_external`, `media_ai` falsos) y requieren proveedor, clave, evaluación de privacidad y autorización de costo.
- **Legal Colombia:** horarios y consentimiento se implementan con la interpretación técnica documentada; antes de activar campañas se requiere validación legal y de las plantillas/textos finales.
