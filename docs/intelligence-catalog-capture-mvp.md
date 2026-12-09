# Captura de productos — MVP y reutilización AWS

Fecha: 2026-12-09. Objetivo del operador: recorrer el catálogo completo; referencia
visual informada de 9.999 productos, no total certificado. La base restaurada
conserva 130 identidades y 220 observaciones (SSM 930fc04e-5f55-4e96-838d-9715abc303db,
lectura agregada: 130 digests latest correctos, stock desconocido y más de 24h
en todos). Los tres directorios de evidencia del censo anterior están ausentes
en PROD. No reconstruir checkpoint ni conceder presupuesto a partir del conteo
WordPress. Verificar recuperación de recibos antes de adoptar un historial.

## Primer incremento

Nueva ruta bakata-catalog-capture registrada en el mismo AdminNavigation
y menú WP. Progreso de identidades respecto a referencia, separado de cobertura
y de ejecución; métricas locales de summary(), no valores históricos fijos.
Se mueve el formulario existente de solicitud/pausa y se conserva el contrato
de opciones, nonce, capability, lock, expiración, no reemplazo y pausa durable.
El POST redirige a la nueva sección. No hay telemetría AWS fingida.
La cifra de referencia es una constante de presentación, no política ni cuota.
La prueba de navegador usa solo la instalación desechable de CI.

## Inventario AWS de solo lectura

La fundación bakata-research-foundation existe en us-east-1. S3 y DynamoDB
son persistentes; ECS activo con cero tareas/servicios y ninguna task
definition activa. Lambda coordinator State=Active pero ReservedConcurrentExecutions=0
y plantilla index.handler placeholder disabled. El ledger describe cuatro items
(conteo aproximado de DescribeTable); bucket cuatro objetos bajo fixture-research.
Los tres repositorios originales contienen 2 imágenes coordinator fixture,
1 MariaDB fixture y 1 worker fixture, respectivamente. Los repositorios nuevos
research-live-worker, live-proxy, coordinator y research-worker no tienen imágenes.
El perfil y anchor lector están deshabilitados; grupo watchdog sin schedules.
No equivale a infraestructura live admitida ni a autorización.

## Siguiente incremento — reutilización de ECS

Reutilizar cluster, ledger y evidence bucket, preservando el prefijo fixture;
estudiar los adaptadores research_pair_dynamo_ledger y worker/proxy AWS existentes.
Antes de ejecución real, revisar contrato de red, identidad, imágenes y costos,
y publicar artefactos por el pipeline autorizado con digest y evidencia del SHA.
El coordinador actual no despacha tareas: necesita un contrato operativo revisado.
Empezar con una tarea sintética aislada, luego una ventana real autorizada,
con una reserva por página, deduplicación, verificación de evidencia y checkpoint.
No paralelizar llamadas al proveedor hasta tener un límite documentado/admitido.
Una referencia 9999 implica aproximadamente 1000 páginas si son de 10 filas;
no afirma presupuesto ni terminal. Debe verificarse el historial, la paginación,
el máximo autorizado, la caducidad, pausa y tratamiento de intentos inciertos.
Mantener el timer/identidad live apagados hasta aceptación. La UI no concede
permisos AWS ni modifica credenciales. El camino de instalación/activación del
broker no se implementa en este cambio. No publicar productos ni enviar pedidos.
No cambiar TEST ni comercio. No se mutó AWS en esta auditoría.
