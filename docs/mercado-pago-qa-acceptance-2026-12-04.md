# Aceptación E2E de Mercado Pago en QA — 2026-12-04

## Dictamen

**NO-GO / aceptación comercial bloqueada.** Se verificó el entorno QA y su
configuración visible mediante Browser, pero Mercado Pago no está instalado y no
hay un proveedor de pago configurado. No se completó ningún checkout, pedido,
pago ni llamada a proveedor. Este documento registra el bloqueo; no acredita un
E2E de sandbox.

## Alcance y entorno observado

- Destino autorizado: `https://qa.bakata.store` (solo QA).
- Browser: Chrome conectado; la sesión QA abrió WordPress Admin.
- La lista de plugins muestra WooCommerce **11.3.1**, WordPress **7.1.5**,
  Bakatá Core 0.8.0, Akismet 5.7.2 y Hello Dolly 1.7.2. Mercado Pago no figura
  entre los plugins instalados.
- WooCommerce → Ajustes → Pagos muestra la ubicación comercial Colombia y el
  encabezado “Payment providers”, sin proveedores listados. No hay una opción
  Mercado Pago ni un modo de pruebas que se pueda verificar.
- La lectura de `/wp-admin/plugin-install.php` respondió:
  “Sorry, you are not allowed to access this page.” No se intentó eludir ese
  control ni instalar archivos por otra vía.
- No se interactuó con la tienda de producción. No se modificaron opciones,
  credenciales, carrito, inventario, pedidos o estado del despliegue.
- El SHA que corre actualmente en QA no se pudo confirmar desde la interfaz
  observada.

### Evidencia Browser sanitizada

- [Plugins instalados](evidence/mercado-pago-qa-2026-12-04/plugins.png)
- [Pagos configurados en WooCommerce](evidence/mercado-pago-qa-2026-12-04/payment-settings.png)
- [Acceso denegado al instalador](evidence/mercado-pago-qa-2026-12-04/installer-denied.png)

Las capturas excluyen credenciales, tokens, datos de clientes y valores de
formularios.

## Revisión del paquete y las puertas BQI

La página oficial del directorio WordPress observada en Browser anuncia
**Mercado Pago payments for WooCommerce 8.11.0**, con WordPress 6.3+ y “tested
up to” 7.1.5. El paquete oficial previamente auditado y documentado en
[`payments-colombia.md`](payments-colombia.md) declara WooCommerce probado hasta
**11.0.1**; QA usa **11.3.1**. La declaración de HPOS y Blocks del plugin no
equivale a una prueba de esta combinación.

[`bqi-qa-infrastructure.md`](bqi-qa-infrastructure.md) requiere revisar versión
oficial compatible, instrucciones de sandbox, identidades de comprador y
vendedor, y firma/comportamiento de webhooks antes de instalar. También indica
que los cambios de archivos están restringidos y que la ruta de webhooks está
denegada por defecto. La sesión actual no tiene permiso para acceder al
instalador; por tanto, no instalé ni activé el plugin.

## Matriz de escenarios

| Escenario | Resultado | Evidencia / límite |
|---|---|---|
| Acceso Browser al QA y a WordPress Admin | **PASS** | Sesión QA activa; título y dominio identifican el entorno QA. |
| Confirmar plugins instalados | **PASS** | Lista visible: cuatro plugins; Mercado Pago ausente. No se inspeccionaron los dos plugins Must-Use. |
| Confirmar método de pago disponible | **FAIL — prerrequisito** | Ajustes de pagos no muestra proveedor alguno. |
| Instalar plugin desde la sesión actual | **BLOCKED** | WordPress rechaza el acceso al instalador. No se intentó otra vía. |
| Modo de pruebas del gateway | **BLOCKED** | No existe gateway Mercado Pago que permita verificarlo. |
| Navegación cliente, producto, carrito y checkout | **BLOCKED / no ejecutado** | Se detuvo antes de modificar el carrito o iniciar checkout al no existir gateway. |
| COP, descuentos, impuestos y envío en checkout | **BLOCKED / no ejecutado** | Requiere checkout QA utilizable con método de pago autorizado. |
| Aprobado, rechazado, pendiente, cancelado, abandono y reintento | **BLOCKED / no ejecutado** | No hubo sandbox/gateway; no se simularon pagos como si fueran reales. |
| Duplicados, recarga posterior al pago y estados de pedido | **BLOCKED / no ejecutado** | No se creó ningún pedido. |
| Escritorio/móvil y checkout clásico/Blocks | **BLOCKED / no ejecutado** | Sin gateway; no hay aceptación funcional de estos flujos. |
| Webhooks: firma, repetición, orden, idempotencia y conciliación | **BLOCKED / no ejecutado** | No hay integración instalada; BQI documenta la ruta de webhooks denegada por defecto. |
| HPOS, inventario, notificaciones y privacidad de logs | **BLOCKED / no ejecutado** | Sin transacción ni integración no se ejercitaron estos efectos. |
| Pago real o tráfico a producción | **NOT RUN** | Prohibido; no hubo acceso ni interacción con producción. |

## Pruebas locales y automatización

- El repositorio contiene `PaymentPreview`, un contrato **en memoria**, no un
  adaptador de Mercado Pago, no persiste recibos y no valida firmas ni muta
  pedidos. Su prueba es `scripts/test-payment-preview.php`.
- Esta prueba **no se pudo ejecutar** en esta sesión: `php` no está en PATH y el
  daemon Docker no está disponible (`docker` no pudo conectar con
  `dockerDesktopLinuxEngine`). El CI documenta la ejecución aislada con imagen
  PHP fijada; no se descargó ninguna imagen.
- `qa/package.json` fija Playwright 1.65.1 y los módulos locales existen, pero
  no se ejecutó Playwright contra el checkout: no hay gateway y no se debe
  presentar la cobertura de storefront como aceptación de pagos.
- El historial de `payments-colombia.md` contiene resultados previos de
  simulación; no se cuentan como pruebas ejecutadas en este informe.

## Resultado y siguiente paso seguro

No se encontró un defecto corregible en una integración de Mercado Pago: la
integración falta. La corrección no debe consistir en saltarse el permiso del
instalador o las restricciones BQI. Antes de reanudar se requiere que el
responsable de QA:

1. Autorice y habilite por el proceso BQI una instalación revisada en QA, luego
   de resolver/documentar la compatibilidad del plugin con WooCommerce 11.3.1.
2. Configure las credenciales **de prueba** en el mecanismo secreto aprobado,
   sin enviarlas por chat ni registrarlas; confirme que las identidades de
   vendedor y comprador son cuentas de prueba distintas.
3. Autorice por separado la ruta de notificación necesaria para el sandbox y
   defina cómo validar firma, duplicados y reconciliación.

Hasta que estas puertas estén cerradas, la decisión permanece **NO-GO para
Mercado Pago en QA**. No se creó un pedido, transacción ni despliegue. Este
informe y sus capturas se adjuntan como evidencia al PR #151 existente; no se
fusiona ni despliega.
