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
