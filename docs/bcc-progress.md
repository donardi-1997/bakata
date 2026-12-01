# Bakatá Conversational Commerce — avance BCC-01..11

Estado: implementación offline, segura por defecto, sin credenciales Meta/Dropi y sin efectos comerciales reales.

| Bloque | Estado | Evidencia | Pendientes/bloqueos |
|---|---|---|---|
| BCC-01 | Parcial implementado | `Contracts`, `DryRun`, `Config`, gates y `test-whatsapp-foundation.php`, `test-bcc-meta.php` | Integrar runtime y panel de configuración |
| BCC-02 | Implementado offline | `Meta.php`: Cloud API oficial, firma, handshake, BSUID, estados, preferencias, media | Credenciales y webhook público faltantes por diseño |
| BCC-03 | Implementado | `Store.php`: SQLite/PDO + `$wpdb`, migración v1, tablas, inbox/outbox, locks, dedup, auditoría; `test-bcc-store.php` | Validación MariaDB en CI/runtime |
| BCC-04 | Implementado offline | `Policy.php`: consentimiento, STOP/BAJA, supresión, horario Colombia, frecuencia, catálogo de plantillas | Validación legal final; sincronización requiere WABA |
| BCC-05 | Pendiente siguiente | Contratos base reutilizables | Woo CRUD/HPOS, COD y dirección |
| BCC-06 | Parcial | Admin Intelligence visual reutilizable | Bandeja BCC, asignación y configuración |
| BCC-07 | Pendiente siguiente | Configuración de proveedor y gates AI | Agente, herramientas y media guardrails |
| BCC-08 | Pendiente | — | Dropi solo mediante integración autorizada existente |
| BCC-09 | Parcial base | tablas `carts`, `campaigns`, supresión/frecuencia | Automatizaciones y consentimiento |
| BCC-10 | Parcial base | tablas `attributions`, `counters`, costos de mensajes | Panel de métricas BCC |
| BCC-11 | Parcial implementado | kill switch, secretos fuera de DB, Vault, auditoría, límites, breaker, E2E offline | retención/exportación/eraser y runtime |

## Reglas de seguridad verificadas

- `live_send`, `campaigns`, `order_writes`, AI externo y media AI están apagados por defecto.
- Un timeout de Meta se marca `ambiguous`; no se reintenta ciegamente.
- Los identificadores preferidos son BSUID y hash HMAC; el teléfono solo queda cifrado para resolver un envío.
- Todas las entradas de webhook se autentican antes de normalizarse; los payloads tienen límite de 3 MiB.
- Los datos personales se omiten de la auditoría.
- El precio base Dropi no se interpreta como costo de adquisición.

## Pruebas locales actuales

En PHP 8.3 aislado: `test-whatsapp-foundation.php`, `test-bcc-meta.php`, `test-bcc-store.php` y `test-bcc-policy-outbox.php` pasan; lint de `src/WhatsApp/*.php` pasa. Sin AWS, sin envíos, sin campañas y sin datos personales reales.
