# Bakatá Advanced Analytics — avance BAA-01..11

Estado: implementación offline y segura por defecto. No hay credenciales, solicitudes externas, pagos ni despliegues.

| Bloque | Estado | Evidencia | Pendientes reales |
|---|---|---|---|
| BAA-01 | Implementado | `Analytics/Event.php`, `Preview.php`, `test-analytics-foundation.php` | validar CI y revisión del PR #125 |
| BAA-02 | Implementado base | `Consent.php`, `Runtime.php`, banner granular y revocación; `test-analytics-privacy.php` | revisión legal, prueba browser |
| BAA-03 | Implementado opt-in | `Runtime.php`, `DataLayer.php`, captura `page_view`/listas/carrito, configuración GA4/GTM y Consent Mode | IDs reales y validación de conversiones |
| BAA-04 | Implementado opt-in | gate Clarity y bloqueo por defecto | validar masking/configuración |
| BAA-05 | Implementado base | `Adapters.php`, Meta Pixel gate, payload CAPI con `event_id` compartido y `user_data` vacío | token real y prueba dedup live |
| BAA-06 | Implementado base | `WooTracker.php`, hooks CRUD y HPOS compatible | fixture Woo real de pagos/entregas/rechazos |
| BAA-07 | Implementado | `Attribution.php`, UTM sanitizada y first/last touch | persistencia y unión autorizada con BCC |
| BAA-08 | Implementado contrato | `SyncJob.php`, paginación y límites | OAuth/API accounts y scheduler |
| BAA-09 | Implementado base | configuración bajo Bakatá Intelligence y charts existentes | agregación de KPIs persistidos |
| BAA-10 | Implementado | `Recommendations.php`, evidencia observada y prioridad | calibrar umbrales con datos reales |
| BAA-11 | Implementado base | gates, allowlists, deduplicación, permisos, retención cron 90 días y pruebas sin requests pre-consentimiento | E2E Playwright de consentimiento, revocación y páginas sensibles pasa localmente (`qa/analytics-privacy.mjs`); CI pendiente. Siguen pendientes erasure legal y observabilidad |

## Criterios verificados

- Sin consentimiento no se cargan GA4, GTM, Clarity ni Meta; administradores y pruebas quedan excluidos.
- Consentimiento granular; ausencia equivale a denegado y la revocación elimina todos los propósitos seleccionados.
- Los contratos rechazan URL, PII, términos de búsqueda crudos e identificadores de pedido externos.
- WooCommerce sigue siendo fuente comercial; COD no se transforma automáticamente en `purchase`.
- Sin credenciales, endpoints o autorización explícita, sincronización y proveedores permanecen inactivos.
- Métricas y recomendaciones exigen evidencia `observed`; no se mezclan simuladas con observadas.

## Bloqueos

Configuración de cuentas externas, OAuth y pruebas reales quedan para el propietario. El entorno local no tiene PHP/WordPress ejecutable; CI debe ejecutar lint y tests en PHP 8.3.
