# Bakatá Conversational Commerce — avance BCC-01..11

Estado: implementación offline, segura por defecto, sin credenciales Meta/Dropi y sin efectos comerciales reales.

| Bloque | Estado | Evidencia | Pendientes/bloqueos |
|---|---|---|---|
| BCC-01 | Parcial implementado | `Contracts`, `DryRun`, `Config`, gates y `test-whatsapp-foundation.php`, `test-bcc-meta.php` | Integrar runtime y panel de configuración |
| BCC-02 | Implementado offline | `Meta.php` + `Inbound.php`: Cloud API oficial, firma, handshake, BSUID, estados, preferencias, media y endpoint REST | Credenciales y webhook público faltantes por diseño |
| BCC-03 | Implementado | `Store.php`: SQLite/PDO + `$wpdb`, migración v1, tablas, inbox/outbox, locks, dedup, auditoría; `test-bcc-store.php` | Validación MariaDB en CI/runtime |
| BCC-04 | Implementado offline | `Policy.php`: consentimiento, STOP/BAJA, supresión, horario Colombia, frecuencia, catálogo de plantillas | Validación legal final; sincronización requiere WABA |
| BCC-05 | Implementado en simulación | `Commerce.php`: `WooOrderGateway` por CRUD/HPOS, COD, cancelación y validaciones | Activación `order_writes` requiere autorización explícita |
| BCC-06 | Parcial | Admin Intelligence visual reutilizable | Bandeja BCC, asignación y configuración |
| BCC-07 | Implementado offline | `RuleBasedAgent`, `ToolRegistry`, `ConversationContext`, proveedor intercambiable, bloqueo de prompt injection y media AI deshabilitada | Proveedor externo/media AI permanecen apagados |
| BCC-08 | Implementado en simulación | `AuthorizedLogisticsGateway` y `LogisticsNotifications` con dedup | Conector Dropi real requiere cuenta/captura autorizada |
| BCC-09 | Implementado en planificación | `Marketing`, `Automations`, carritos y planes de recuperación con consentimiento | Dispatcher/campañas reales siguen bloqueados |
| BCC-10 | Implementado base | `Metrics`, `attributions`, `counters`, costos de mensajes y valores desconocidos explícitos | Panel BCC pendiente |
| BCC-11 | Implementado offline | kill switch, secretos fuera de DB, Vault, auditoría, límites, breaker, `Privacy` export/eraser y E2E offline | activación runtime requiere revisión operativa |

## Reglas de seguridad verificadas

- `live_send`, `campaigns`, `order_writes`, AI externo y media AI están apagados por defecto.
- Un timeout de Meta se marca `ambiguous`; no se reintenta ciegamente.
- Los identificadores preferidos son BSUID y hash HMAC; el teléfono solo queda cifrado para resolver un envío.
- Todas las entradas de webhook se autentican antes de normalizarse; los payloads tienen límite de 3 MiB.
- Los datos personales se omiten de la auditoría.
- El precio base Dropi no se interpreta como costo de adquisición.

## Pruebas locales actuales

En PHP 8.3 aislado: `test-whatsapp-foundation.php`, `test-bcc-meta.php`, `test-bcc-store.php`, `test-bcc-policy-outbox.php`, `test-bcc-commerce.php`, `test-bcc-inbound.php` y `test-bcc-e2e.php` pasan; lint de `src/WhatsApp/*.php` pasa. Sin AWS, sin envíos, sin campañas y sin datos personales reales.

`test-bcc-runtime.php` también pasa sobre WordPress + MariaDB + WooCommerce reales en Docker. Cubre migración de tablas, registro REST, handshake y HMAC, deduplicación, worker inbox, persistencia de contacto/conversación/mensaje, outbox simulado, presupuesto y métricas, recuperación de carrito con consentimiento, exportación/anonimización, pedido por Woo CRUD compatible con HPOS y denegación de `manage_woocommerce` a un suscriptor. La QA de navegador confirmó la bandeja (5 KPIs, filtros y tabla) para administrador y la respuesta “Sorry, you are not allowed to access this page” para el suscriptor.

## Bloqueos externos documentados

- **Meta:** faltan WABA, número, access token, app secret y dominio HTTPS público. Por presupuesto USD 0 no se verifican envíos reales ni callbacks desde Meta; `live_send` continúa apagado. El adapter, firma y webhook se prueban con fixtures firmados.
- **Plantillas Meta:** crear/sincronizar plantillas reales requiere WABA y revisión de Meta. El catálogo y API están implementados, pero no se envía ninguna solicitud sin credenciales.
- **Dropi/Dropify:** no existe API Dropi directa autorizada. BCC solo consulta el pedido Woo/HPOS y metadatos producidos por la integración Dropify existente. No despacha ni modifica pedidos en Dropi.
- **IA y media:** proveedor externo, transcripción e interpretación permanecen apagados (`ai_external`, `media_ai` falsos) y requieren proveedor, clave, evaluación de privacidad y autorización de costo.
- **Legal Colombia:** horarios y consentimiento se implementan con la interpretación técnica documentada; antes de activar campañas se requiere validación legal y de las plantillas/textos finales.
