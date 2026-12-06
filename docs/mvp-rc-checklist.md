# MVP tienda piloto — Release Candidate GO/NO-GO

> **Aviso de vigencia (2026-12-05):** este archivo conserva un snapshot de la
> rama `bakata-nightly/rc-mvp`; sus referencias a staging/Dev y a
> `deploy_dev` no describen el estado actual de `main`. El inventario vigente,
> los PR, las ejecuciones de CI y los bloqueos del MVP están en
> [`integration-status-2026-12-05.md`](integration-status-2026-12-05.md).

**Estado:** NO-GO para tráfico público, pedidos reales o producción. Rama de trabajo `bakata-nightly/rc-mvp`; los cambios nuevos no están fusionados. No se usaron credenciales de proveedores, clientes reales, pagos ni campañas. La evidencia local usa un proyecto/volúmenes Docker aislados y datos sintéticos.

> Este checklist es una instantánea histórica, no un runbook vigente. El QA
> Lightsail existente está bajo control de OC-2; `bakata-dev-2gb` se clasifica
> como producción histórica. La política actual está en
> [`qa-production-promotion.md`](qa-production-promotion.md); no ejecutar las
> antiguas instrucciones Dev/staging de abajo.

## Estado por frente

| Frente | Estado verificable | Bloqueo / siguiente paso | Responsable |
|---|---|---|---|
| Runtime de desarrollo/CI | **Implementado en esta rama:** imágenes MariaDB, WordPress Apache y WP-CLI fijadas por digest; core WP 7.1.5 y WooCommerce 11.3.1 comprobados por bootstrap; PHP CLI por digest; Node 22.23.5, Playwright/axe/Lighthouse y transitivas fijados. | CI de esta rama pendiente. Pins exigen revisión y ensayo limpio cada vez que se actualicen. | Ingeniería |
| Staging aislado | **Histórico/parcial:** Docker local separa proyecto, red y volúmenes; el QA Lightsail operativo es independiente y está bajo OC-2. | Inventariar estado/runtime y candidate con autorización; no provisionar BQI ni tocar el QA activo como parte de este checklist. | Infra/propietario |
| Producción y aprobación | **No implementado / NO-GO.** CI no tiene job de despliegue; el BPR actual es plan-only. El rol/documento heredado `Bakata-DeployDev` persiste, pero no es un camino autorizado. | Revisar la matriz BPR vigente, crear handoff/provenance y adapters dedicados, aprobar Environment `production` y permisos mínimos en un cambio explícito. No reutilizar el rol ni target histórico. | Propietario + Infra |
| Checkout colombiano | **Corregido y probado localmente y en CI** en WP 7.1.5/Woo 11.3.1: error accesible, relación ARIA, Tab, código postal opcional, carrito/retorno y axe en 320/768/1440, positivo y negativo. E2E local adicional 2026-12-02 en 320/768/1440: COP, envío sintético 12.000 COP, no se envió pedido. Detalle de evidencia en [`audit-mvp.md`](audit-mvp.md). | Pruebas manuales con lectores de pantalla/navegadores no disponibles. Sandbox de pasarela, pedido completo y accesibilidad asistiva aún pendientes. | Ingeniería + QA |
| SEO/performance storefront | **P2 SEO corregido**: homepage ahora emite meta description segura y condicional; Playwright regression pasó. Lighthouse local single-run después: performance 0.99, accessibility 1.00, best-practices 1.00, SEO 1.00; FCP/LCP 1.73 s, TBT 22 ms, CLS 0. | Antes del cambio SEO era 0.92 (sin description). Métricas son una muestra local no-SLO; rendimiento no es atribuible al cambio de metadatos. Falta carga representativa en staging. Evidencia: [`audit-mvp.md`](audit-mvp.md). | Ingeniería + QA |
| Pagos | **Sin pasarela conectada.** CI usa transferencia y envío ficticios solo en base desechable; el E2E bloquea envíos de pedido. | Elegir pasarela/medios, solicitar cuenta de sandbox, validar firmas/webhooks, idempotencia, estados, impuestos, reembolsos, cancelación y conciliación. No inventar credenciales ni procesar cobros. | Propietario + Finanzas |
| Catálogo y logística | Bakatá Intelligence tiene contratos y vistas offline/read-only; fuentes sintéticas no se publican como productos. Checkout de CI usa envío de 12.000 COP ficticio. | Cargar y revisar SKU, proveedor, costo, stock/frescura, precio, margen neto, cobertura/tarifas, devoluciones y licencias por SKU. Requiere fuente/acceso y decisión comercial. | Comercial/Operaciones |
| Dropi/Dropify | **Bloqueado correctamente.** Dropify auditado no está habilitado por esta tarea; TLS y contrato/compatibilidad siguen siendo NO-GO. | Obtener versión corregida, contrato y sandbox autorizado; auditar versión exacta y comprobar TLS, HPOS, Blocks y despacho controlado. No evadir controles del proveedor. | Propietario + proveedor |
| Seguridad/dependencias | **Parcial:** runtimes principales fijados; fixture de Analytics exige WP-CLI y host localhost; otras fixtures revisadas tienen límites equivalentes. | Ejecutar escaneo de secretos/dependencias/imágenes en CI, corregir hallazgos y revisar accesos/admin/2FA. No hay auditoría externa ni pentest. | Seguridad |
| Backup/restore/alertas | **Evidencia histórica reportada, no atribuible a la versión actual:** un restore drill en Docker desechable recuperó WP 7.1.5/Woo 11.3.1, un pedido sintético `pending` y un archivo de uploads; plataforma y SHA no quedaron registrados. El código actual tiene suite CI sintética Linux y exige lock. | RPO/RTO aceptados, restore desde copia S3 en infraestructura equivalente y alerta externa de fallo/integridad/salud pendientes. No cubre writers externos, cron/CLI paralelo ni tablas no transaccionales. | Infra/Operaciones |
| Legal/privacidad | Consentimiento granular, revocación, minimización y gates están implementados; proveedores siguen desactivados. | Revisión legal Colombia y aprobación de términos, privacidad, garantías, retracto/devoluciones, impuestos/facturación y textos finales. GA4/Meta/Clarity/WhatsApp/IA/campañas apagados hasta autorización. | Propietario + asesor legal |
| Migración/rollback de release | Los schemas BCC/analytics tienen migraciones versionadas con pruebas; los antiguos checks Dev no prueban salud de QA/producción. | No existe rollback activo de BD/código ni ensayo de migración inversa en destino. Definir backup previo, migraciones expand/contract, rollback verificable y ensayo aislado antes de cualquier deploy. | Ingeniería + Infra |

## Evidencias ya ejecutadas en esta rama

- Proyecto Docker independiente `bakata-rc`; bootstrap limpio con WordPress `7.1.5`, WooCommerce `11.3.1`, MariaDB healthcheck y tema/Core activos.
- Checkout positivo: `038b494e-6eaf-45f0-a728-da5c72680148`; tres tamaños, cero fallos. Axe 4.14.1: cero violaciones e incompletos.
- Checkout negativo: `9ffc448b-5063-4e75-b36e-4e392477d237`; correo inválido anunciado/asociado, Tab operable, tres tamaños, cero pedidos enviados. Axe: cero violaciones e incompletos.
- Prueba `qa/checkout-accessibility.mjs`: relaciones ARIA dinámicas, preservación de descripciones y mensaje nativo, limpieza al corregirse y referencia ausente.
- CI de esta rama en el SHA `07a4b414d124ad1053975627ce1aa214f76eb9e2`: Foundation checks `46782226834` pasó (incluido bootstrap limpio y E2E de checkout); Browser QA `46782226696` pasó. `deploy_dev` fue **skipped** para este pull request; no se desplegó.
- Tras registrar la evidencia, CI se volvió a ejecutar en el SHA actual `1d2c423348b3d105152e94be448c6bfd1b665b71`: Foundation checks `46783260125` y Browser QA `46783259973` pasaron; `deploy_dev` fue **skipped**. No se desplegó.
- La documentación de evidencia se validó luego en SHA `9ca9fddb96aa096cbfc9c970f5e7e6f780cc654d`: Foundation checks `46784237931` y Browser QA `46784237939` pasaron; `deploy_dev` fue **skipped**. No se desplegó.
- Ensayo adicional histórico de backup/restore (Docker, 2026-12-02): `BAKATA_BACKUP_RESTORE_DRILL=1 bash scripts/test-backup-restore.sh` fue reportado como pasado; WordPress `7.1.5`, WooCommerce `11.3.1`, pedido sintético ID 10 y marcador de uploads se verificaron tras restaurar. Duraciones observadas `snapshot=25s`, `restore=38s`; ambos proyectos y volúmenes temporales fueron eliminados. No quedó registrada plataforma/SHA. No acredita soporte Windows/MSYS; la versión actual rechaza allí y requiere Linux con lock canónico.
- CI de `main` antes de esta rama: `96afba9`, Foundation checks y `deploy_dev` exitosos.
- Reportes JSON y capturas son locales y sintéticos bajo `qa/reports/checkout-runs/` (ignorado por Git); no son evidencia de sandbox real.

## Puertas de salida

1. **RC técnico:** CI en `9ca9fdd` pasó antes del cambio de backup actual; este commit requiere nueva ejecución completa, que también debe incluir el restore drill. Lint PHP/JS/Python, suites unitarias e integración, bootstrap desde cero, checkout positivo/negativo y test de carrito completados en ese SHA; auditoría npm sin vulnerabilidades conocidas. No se creó tag candidato ni se desplegó a producción.
2. **Staging privado:** provisionar host aislado y protegido por autenticación; configurar DNS/TLS/cuentas/secretos propios de staging, carga de catálogo sintético y backup separado. Desplegar únicamente el SHA aprobado; demostrar migración, healthcheck, rollback y restore drill. No indexación ni acceso público.
3. **Sandbox comercial:** pasarela y proveedor autorizados explícitamente; probar firma, reintentos/dedupe, pedido, cancelación/reembolso y conciliación con datos/métodos sandbox. Dropify permanece apagado salvo que supere su gate independiente.
4. **GO comercial:** aprobación escrita del propietario, legal y operaciones; catálogo/costos/logística revisados; soporte e incident response definidos; alertas/backup/RPO/RTO aceptados. Solo entonces diseñar y aprobar una ventana de producción con reviewers.

**No convertir una prueba local/CI en evidencia de pago, proveedor, restauración, tecnología asistiva o producción.**
