# Auditoría del repositorio — 2026-12-01

## Alcance

Se revisaron la aplicación WordPress/WooCommerce, Bakatá Core, BCC WhatsApp, el servicio Intelligence, Compose, CI, scripts PHP/Python/JavaScript/Shell, fixtures y archivos de configuración.

## Validaciones reproducibles

- PHP 8.3: lint de los 72 archivos PHP bajo `wp-content`.
- Python 3.12: AST válido en 270 archivos de scripts y Intelligence.
- JSON: 21 archivos parseables.
- JavaScript/MJS: `node --check` válido en QA y research.
- Shell: sintaxis válida tras normalizar CRLF del checkout Windows; los blobs del repositorio se validan en CI Linux.
- Compose: configuración válida para la tienda y Intelligence.
- BCC offline: todos los `test-bcc-*.php` pasan.
- Intelligence: 695 pruebas, `OK (skipped=19)`; los skips son escenarios condicionados.
- Runtime: WordPress + MariaDB + WooCommerce pasa webhook, colas, privacidad, HPOS CRUD, campañas, logística, alertas y proyección Intelligence.
- Design system: tokens y ratios de contraste pasan validación estática.

## Mejoras aplicadas durante la auditoría

- El borrado de privacidad ahora elimina asociaciones de mensajes, conversaciones, consentimientos, outbox, atribuciones y eventos logísticos; los carritos se desvinculan y la identidad se anonimiza.
- La retención cubre mensajes, inbox, outbox, carritos, eventos, atribuciones y auditoría.
- Se añadió `test-bcc-privacy-retention.php` para comprobar esas garantías.
- El fixture runtime de observabilidad usa un outbox independiente del fixture de privacidad, evitando que una prueba dependa de datos que ya fueron borrados.
- La cola de chats IA es independiente de los filtros de la tabla y la validación de operadores exige capability BCC.

## Riesgos y bloqueos que permanecen documentados

- Meta, Dropi/Dropify e IA externa no tienen credenciales/sandbox autorizados; no se activan efectos comerciales.
- Los scripts Shell aparecen con CRLF en el checkout Windows; la validación local debe normalizar stdin o ejecutarse en Linux. No se cambió masivamente el formato para evitar ruido innecesario.
- Los skips de Intelligence requieren servicios/escenarios específicos y no representan una falla de los contratos offline.
- La rentabilidad completa requiere COGS, reembolsos, fees de pago y gasto publicitario; se expone como desconocida, no se inventa.
