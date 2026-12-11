# Piloto de sincronización de observaciones Dropi — candidato no activo

Objetivo: actualizar precio informado, precio sugerido y existencias observadas, no inventario vendible, de los borradores existentes #21 y #26. No publicar, cobrar, despachar, cambiar SKU o precios comerciales.

## Límites propuestos
- Cada 30 minutos; máximo 2 consultas de detalle por ciclo y 96 en cualquier ventana móvil de 24 horas.
- Solo GET de detalle de producto con identidad y recibo local verificados; no recorrido de catálogo, POST, PUT, pedidos ni importaciones remotas.
- Prioridad a la observación más antigua; los intentos fallidos también consumen presupuesto. No reintento dentro del mismo intervalo.
- Un intento reservado/incierto sin reconciliar detiene el piloto. Sin ejecución acumulada al reiniciar.
- Estos límites son propuestas operativas locales, no límites oficiales confirmados de Dropi.

## Autorización pendiente
El proxy comercial vigente requiere manage_woocommerce y respeta denegaciones anteriores. No se suplanta usuario, ni se extrae o copia token, ni se modifica ese guard. La identidad de Intelligence tiene otro propósito y ventanas de aprobación; no se autoriza reutilizarla. Antes de cualquier ejecución sin sesión, definir/obtener autorización de servicio para lectura de detalle del proveedor, vincularla al transporte permitido y revisar expresamente esa integración. No hay identidad nueva, credencial, timer ni cambio de IAM/Nginx en este candidato. Si el proveedor no admite autorización apropiada, conservar actualización manual.

## Código y aceptación
DropifyRefreshPlan.php es una función pura que selecciona candidatos vencidos y aplica presupuesto al ledger aportado. No es un runner ni un mecanismo de reserva persistente. Para activarlo faltan un adaptador autorizado, inventario de candidatos con recibo y estado validados, ledger durable con reserva previa, exclusión concurrente, manejo de expiración y auditoría sin secretos, prueba negativa de escritura, una ejecución supervisada y verificación de rollback. No usar esta clase por sí sola como autorización o garantía de tasa. Mantener deshabilitados WP-Cron/AS comercial; no ejecutar su backlog. P0 imágenes permanece separado.

Pruebas offline: límites, prioridad, fallos, presupuesto móvil, intentos inciertos y entradas inválidas. El piloto no se instala por pasar fixtures. El checklist principal permanece 7/27.

## Registro persistente candidato
DropifyRefreshLedger.php mantiene un registro JSON privado para el piloto de #21 y #26. Inicialización explícita, lock exclusivo no bloqueante, reserva previa, archivo temporal con fsync y rename, fsync del directorio, presupuesto móvil mediante el planificador. Un intento reservado o incierto bloquea las siguientes reservas incluso después de reiniciar; nunca se reconcilia automáticamente. Los resultados son terminales; solo se podan intentos terminales fuera de 24 h. Un archivo ausente, corrupto o reloj regresivo rechaza la ejecución. El ledger supone un directorio privado administrado, filesystem local con fsync y un único actor de escritura bajo el mismo lock. No es autorización de transporte, no configura cron y no contiene credenciales. Falta un procedimiento de reconciliación y runner integrado autorizado; no instalar en producción por pasar los fixtures.

## Investigación de autorización y cron nativo — 2026-12-11
Dropi documenta tokens de integración de tienda y automatización de inventario: https://dropi.co/integraciones. Publica Swagger de producción https://api.dropi.co/integrations/documentation y pruebas https://test-api.dropi.co/integrations/documentation; la consulta web no recuperó sus esquemas, por lo que no se ha comprobado un token de alcance exclusivo de lectura, autorización para este proceso particular ni límites numéricos. La existencia de tokens de integración no equivale a permiso de reutilizar el token de otro sistema.
Auditoría de solo lectura del plugin instalado (SSM 01ac0f45-46e4-4611-992c-7668c01b6b62, ed9e693b-e75d-45f1-9955-1447817e5007, 16a1acff-2643-4b60-b109-b5a610eb5d6f SUCCESS): Dropify registra opcionalmente update_stock_event cada 14400 segundos; update_stock_job retorna true inmediatamente, por lo que no sincroniza. Código posterior inalcanzable selecciona publicados con _dropi_product y usa _dropi_token de metadatos, ruta antigua products/{id}, modifica stock de venta; no es compatible con borradores locales actuales. Opción nativa vacía, evento ausente, WP-Cron deshabilitado. No habilitar ni retirar el retorno anticipado. Se conserva el importador y refresco manual operativos.
Decisión: detener desarrollo auxiliar hasta confirmar autorización oficial de integración sin sesión, si existe una credencial separada para lectura de detalle, su alcance y límite de tasa. Solicitar al operador verificar Mis Integraciones en Dropi sin regenerar token WooCommerce ni compartir secretos. Si no existe permiso apropiado, continuar con refresco manual antes de venta y priorizar P0 multimedia y cotizaciones reales. No se ha modificado producción, IAM, credenciales, ni cron.
