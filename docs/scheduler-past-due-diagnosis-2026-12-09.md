# Diagnóstico P0 Action Scheduler past-due (2026-12-09)
+
+Estado: causa raíz identificada; runner preparado con política default-deny,
+no instalado ni ejecutado en PROD. No se borraron, cancelaron ni ejecutaron
+acciones masivamente y no se desbloqueó HTTP.
+
+## Evidencia read-only
+
+SSM `568e201b-4f5d-4e76-b519-f7f1b8093e97`, Success/0. No arranca WordPress:
+parsea opciones nativas y consulta tablas AS en transacción READ ONLY.
+
+| Observación | Valor |
+|---|---|
+| `DISABLE_WP_CRON` | `true` vía `WORDPRESS_CONFIG_EXTRA` |
+| `WP_HTTP_BLOCK_EXTERNAL` | `true` |
+| Cron del sistema / crontab root / www-data | ninguno |
+| Timers relevantes | solo `bakata-control-host.timer`, no runner de AS |
+| Claims AS | 0 (sin lease colgada) |
+| Evento WP-Cron `action_scheduler_run_queue` | vencido ~141 879 s |
+| Eventos WP-Cron vencidos | 20 de 22; mantenimiento horario/diario |
+| Acciones AS `pending` | 13, todas vencidas, attempt=0, sin claim |
+| Última actividad AS `complete` | 2026-12-08 07:57 UTC |
+| Acciones `failed` en el grupo consultado | 0 |
+| Grupos/plugins | `ActionScheduler`, `woocommerce`, `wc-admin-data`, `count` |
+
+Root cause: **no hay runner de Action Scheduler**. WP-Cron está deshabilitado y
+no existe cron/timer WP-CLI que ejecute AS. No es una cola huérfana de la
+migración ni un claim bloqueado: son tareas recurrentes normales de
+mantenimiento WooCommerce que dejaron de procesarse desde el 2026-12-08.
+
+## `%1$d` sin sustituir
+
+`ActionScheduler_AdminView.php` de PROD tiene SHA-256
+`8ca0189e4580491b1e4ed7a70bc93c6976ae6d9980780653a1f9a174b237ed22`, idéntico
+al ZIP oficial WooCommerce 11.3.1. Es un defecto upstream:
+el aviso pasa `_n(...)` a `wp_admin_notice()` sin `sprintf`; `_n` elige
+singular/plural pero no interpola `%1$d`/`%2$s`. No se parchea el núcleo de Woo.
+
+## Impacto evaluado
+
+- WooCommerce: mantenimiento de sesiones, logs, datos personales, rate limits,
+  cancels de impagos, scheduled sales, contadores y admin diario atrasados.
+- Action Scheduler: housekeeping recurrente atrasado.
+- Bakatá Core/BCC: `bakata_bcc_health` y proyección horaria vencidas en WP-Cron;
+  no dependen de la cola AS observada.
+- Mercado Pago y Dropi: no había despachos pendientes de proveedor en esta
+  foto. Los gateways están apagados; no se infiere que pagos o sync estén sanos.
+- No ejecutar el backlog completo: `woocommerce_cancel_unpaid_orders` y
+  `woocommerce_scheduled_sales` mutan pedidos/precios y requieren revisión A5.
+
+## Corrección durable preparada
+
+`scripts/bakata_scheduler_runner.py`:
+
+- Un solo lock compartido (`/run/lock/bakata-candidate-ops.lock`), sin esperar:
+  si está ocupado, registra `skipped-lock-busy` y no ejecuta.
+- Verifica host/root, binding de DB existente y lock root 0600.
+- Lote AS máximo de 5, concurrencia 1, sin async/loopback, sin WP-Cron.
+- Relee la cola pendiente antes de ejecutar: si un hook es desconocido o está
+  en revisión obligatoria, `policy-hold` y no invoca el runner.
+- Nunca cancela, borra o reintenta; los fallos solo se reportan.
+- Estado atómico 0600 `/var/lib/bakata/production/scheduler-status.json`,
+  schema `bakata-scheduler-status-v1`, solo agregados: decisión, pendientes,
+  vencidos, fallidos, en curso, completados, hooks desconocidos/en revisión.
+  Sin IDs, argumentos, PII, credenciales ni logs.
+- Unidades `bakata-scheduler-runner.service/.timer` cada 5 min, sin catch-up
+  persistente; no instaladas.
+
+Health para Control: leer el JSON por el host observer, alertar si
+`decision=error`, `in_progress` antiguo, crecimiento de pendientes/vencidos,
+fallidos nuevos o ausencia de actualización. No tratar `policy-hold` como éxito
+comercial: es contención deliberada. La integración del indicador corresponde
+a A1; la clasificación de hooks comerciales a A5; A2 revisa identidad y
+readmisión.
+
+Criterio para la ventana: runner instalado y probado en sandbox, política de
+hooks aceptada, mantenimiento/fence y backup vigentes, y solo entonces una
+ejecución acotada en PROD con observación. Esto no forma parte de la activación
+técnica del runtime por sí mismo, salvo que la release final requiera
+WooCommerce y su cola.
