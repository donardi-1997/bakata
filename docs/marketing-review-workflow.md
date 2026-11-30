# MKT-05A — Flujo sin JSON manual

Objetivo: ningún operador descarga, edita, carga o monta archivos JSON por cada evaluación. JSON canónico sigue siendo un formato interno; la vista final es un archivo generado por el servicio, no por el operador. El código no activa recursos de producción.

## Fuente persistente

ReviewStore de intelligence.marketing_review_store guarda revisiones aceptadas de un experimento en una base SQLite privada independiente (directorio padre 0700 del UID de servicio; archivo 0600, propietario del proceso, regular y sin hardlinks; creación exclusiva y no-follow cuando esté disponible). Si la inicialización falla, intenta eliminar solo el mismo inode creado por esa llamada y permite reintentar; nunca borra una base preexistente o un reemplazo de ruta. Si el filesystem impide la limpieza, se conserva el error original y el archivo parcial requiere atención local. Identidad archive_ref + experiment_ref inmutable, hasta 32 revisiones, 2 MiB de entradas por revisión, DB limitada a 80 MiB. Cadena SHA-256, triggers append-only, revisión optimista y transacciones SQLite. No es firma ni defensa contra administrador privilegiado. Los datos incluyen pseudónimos y evidencias privadas: no montar la base en WordPress, no incluirla en repositorio, respetar retención y acceso mínimo. Sin API pública.

Una vez por experimento, el servicio local de confianza inicializa la base con referencias reales revisadas:

    python -m intelligence.marketing_review_store initialize --reviews /var/lib/bakata-marketing/private/reviews.sqlite --archive-ref ARCHIVE --experiment-ref EXPERIMENT

El productor autorizado entrega directamente objetos Python al método:

    store.accept(ledger, expected_revision, metrics_batch=metrics_batch,
                 attribution=attribution, policy=policy, reviewer_ref=reviewer_ref)

Reutilizar MKT-06 (batch validado) y revisión de atribución ICO/MKT-03, no inventar métricas, órdenes ni aprobaciones. Se recalcula MKT-04/05 contra el ledger actual antes de aceptar. Repetir misma configuración y revisor con revisión actual no crea otro registro; cambios requieren aceptación explícita. No se aceptan registros inválidos ni revisiones obsoletas. Una prueba offline integra ahora `marketing_meta.collect` con el mismo ledger temporal, `ReviewStore.accept` y `refresh`, sin archivos intermedios; esto prueba el contrato fixture, pero no es todavía un productor conectado al servicio desplegado. No existe interfaz interna de revisión autenticada ni captura real de Meta/atribución. No afirmar que toda la entrada humana desapareció.

## Publicación periódica

El proceso refresh lee la última revisión desde SQLite, no un archivo de configuración JSON. Vuelve a evaluar toda la evidencia y utiliza el publicador atómico existente. Mantiene una transacción de lectura del archivo de revisiones durante la publicación; si la revisión del ledger cambió, bloquea, no sustituye automáticamente los hashes revisados. La vista anterior caduca por el lector de 15 minutos. Actualizar la vista no convierte evidencia histórica en datos en vivo. No se necesita manipular el archivo generado.

    python -m intelligence.marketing_review_store refresh --ledger /var/lib/bakata-operational/private/experiments.sqlite --reviews /var/lib/bakata-marketing/private/reviews.sqlite --archive-ref ARCHIVE --experiment-ref EXPERIMENT --directory /var/lib/bakata-marketing/view

Se añaden unidades systemd opt-in bakata-marketing-publish.service/timer (cada cinco minutos), misma identidad confiable bakata-ico para acceder al ledger existente, sin red, límite 256 MiB / CPU 25% / 90 s. Requiere preparación una sola vez por administrador de infraestructura: directorios privados 0700 y vista 2750 con grupo www-data revisado, verificar UID/GID y rutas de instalación, entorno /etc/bakata/marketing-publisher.env propiedad root 0600 con BAKATA_ICO_ARCHIVE_REF y BAKATA_MKT_EXPERIMENT_REF, base inicializada, una revisión auténtica aceptada y montaje de solo lectura compose.marketing.yaml (preservar overlays previos). Revisar systemd-analyze verify, probar ejecución, verificar permisos y recurso disponible, habilitar timer y montaje solo tras autorización. No se cambian recursos AWS, contenedores ni systemd en este PR. Cambiar de experimento requiere seleccionar una base y retirar la proyección anterior tras revisión; no borrar evidencias históricas. Rollback: detener timer y deshabilitar overlay de forma controlada; conservar bases.

## Verificación y alcance

Ocho pruebas con ledger real temporal, incluida una integración del productor fixture: persistencia, reinicio, idempotencia, publicación sin config JSON, integridad, permisos, inicialización incompleta, rechazo de revisión obsoleta, fallos sin sobrescritura y no montar fuentes privadas. CI pasó para `a037720` (Foundation checks, ejecución 46351649584); incluye pruebas offline de inteligencia, PHP y contrato Python/PHP. La prueba integrada verifica paginación completa, objeto del fixture a ReviewStore y proyección minimizada; el informe conserva las autoridades de gasto y ejecución en `false`. En Windows pasó `py_compile` y `git diff --check`; la suite local no es ejecutable por depender de `fcntl`/`geteuid`, y este host no tiene WSL ni Docker. No se ha ejecutado en el host ni probado el timer real. Los módulos previos con CLI de JSON conservan compatibilidad para diagnóstico, no son la ruta periódica. El trabajo posterior debe conectar un productor al servicio en ejecución y formularios de revisión internos autenticados, ampliar vista a múltiples experimentos, y aplicar el mismo principio al catálogo, IC y ICO. El origen de cada evidencia aún necesita autorización y validación independiente. Sin cambios de presupuesto ni campañas.
