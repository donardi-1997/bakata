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
| BCC-07 | Implementado offline | `RuleBasedAgent`, proveedor intercambiable, bloqueo de prompt injection y lista de herramientas | Proveedor externo/media AI permanecen apagados |
| BCC-08 | Implementado en simulación | `AuthorizedLogisticsGateway` y `LogisticsNotifications` con dedup | Conector Dropi real requiere cuenta/captura autorizada |
| BCC-09 | Base persistente | tablas `carts`, `campaigns`, supresión/frecuencia | Automatizaciones y campañas siguen bloqueadas |
| BCC-10 | Implementado base | `Metrics`, `attributions`, `counters`, costos de mensajes y valores desconocidos explícitos | Panel BCC pendiente |
| BCC-11 | Implementado base | kill switch, secretos fuera de DB, Vault, auditoría, límites, breaker, `Privacy` y E2E offline | exportación REST/runtime pendiente |

## Reglas de seguridad verificadas

- `live_send`, `campaigns`, `order_writes`, AI externo y media AI están apagados por defecto.
- Un timeout de Meta se marca `ambiguous`; no se reintenta ciegamente.
- Los identificadores preferidos son BSUID y hash HMAC; el teléfono solo queda cifrado para resolver un envío.
- Todas las entradas de webhook se autentican antes de normalizarse; los payloads tienen límite de 3 MiB.
- Los datos personales se omiten de la auditoría.
- El precio base Dropi no se interpreta como costo de adquisición.

## Pruebas locales actuales

En PHP 8.3 aislado: `test-whatsapp-foundation.php`, `test-bcc-meta.php`, `test-bcc-store.php` y `test-bcc-policy-outbox.php` pasan; lint de `src/WhatsApp/*.php` pasa. Sin AWS, sin envíos, sin campañas y sin datos personales reales.
