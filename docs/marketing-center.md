# MKT-05 — Centro privado de marketing

Muestra un experimento revisado y maduro de MKT-04, con totales, tráfico, campañas y variantes, CPA, CTR, CPC, CPM, ROAS retenido, contribución y causas de revisión. Los grupos no incluyen costos fijos, que se descuentan una sola vez del total. Las ventas orgánicas, ambiguas y no atribuidas se mantienen separadas. Ratios redondeados únicamente para presentación. No ranking, decisiones, API pública, acciones sobre campañas ni acceso de WordPress al ledger.

## Contrato y publicación

Python export(ledger, metrics_batch, attribution, policy) en intelligence.marketing_center recomputa MKT-04 y verifica digest de MKT-02 antes de minimizar la vista. El JSON canónico (máximo 256 KiB) incluye revisión/fecha UTC, período, madurez, referencias opacas, hashes, agregados y flags de autoridad falsos; excluye órdenes, tiempos de clic, URLs, secretos y datos individuales. El PHP valida forma, tipos, duplicados JSON, referencias, fechas, límites, conteos, sumas por variante y no pagados, y contribución total. No autentica fuentes ni verifica la integridad externa de los hashes. Sin carga manual desde navegador ni fallback de caché.

El lector se habilita explícitamente con BAKATA_MARKETING_AUTO=1, usa únicamente /run/bakata-marketing-view/marketing.json y rechaza archivo inexistente, vencido (15 min), fecha UTC distinta, futuro, enlace simbólico, hardlink, permisos inseguros, tamaño o estructura incorrecta. El directorio y reloj deben ser confiables; no es garantía de sincronización con ledger vivo.

La publicación one-shot sigue el patrón ICO-07: flock, archivo temporal exclusivo, 0640, fsync, reemplazo atómico y controles de retroceso/cambio de archivo o experimento. Una evaluación fallida conserva la publicación anterior hasta caducidad. No se instala timer todavía: requiere una fuente operativa de config revisada que refresque los datos y la revisión del ledger, no republicar un informe antiguo para aparentar actualidad. La configuración incluye metrics_batch, attribution y policy, y se limita a 2 MiB; no contener otros campos. El panel admite un experimento a la vez (hasta 200 variantes; 40 pedidos revisados), sin portafolio ni comparaciones multiexperimento.

## Activación futura (no realizada)

En entorno Linux revisado, ejecutar como identidad dedicada con acceso mínimo al ledger y entradas privadas, fuera del webroot. Crear /var/lib/bakata-marketing/view con dueño publicador y grupo de lectura de WordPress (verificar UID/GID), modo 2750; padres de confianza no escribibles por WordPress. No incluir ningún archivo de entrada, base de datos o secreto en el directorio de vista. Desde services/intelligence:

    python -m intelligence.marketing_publish --ledger /ruta/privada/ledger.sqlite --archive-ref ARCHIVE --config /ruta/privada/marketing.json --directory /var/lib/bakata-marketing/view

El comando escribe únicamente marketing.json y lock en el directorio de vista; no hay acceso externo. La config requiere revisión actual del ledger. Para probar el export sin publicar:

    python -m intelligence.marketing_center --ledger /ruta/privada/ledger.sqlite --archive-ref ARCHIVE --config /ruta/privada/marketing.json

Revisar propietario, grupo, permisos, archivo y compatibilidad de recursos antes de optar por compose.marketing.yaml junto a compose.yaml y, si aplica, compose.operational.yaml. El montaje es de solo lectura y no crea automáticamente el directorio. Mantener overlays existentes en COMPOSE_FILE; recrear WordPress solo en ventana aprobada con backup y verificación de salud. El menú Centro de marketing requiere manage_options. Rollback: retirar overlay, recrear en ventana aprobada, conservar los datos privados. Para cambiar deliberadamente de experimento revisar/retirar la proyección previa antes de publicar; no eliminar ledger. No se ha habilitado producción ni desplegado nada.

## Validación

Dos pruebas de exportación, dos de publicación con ledger temporal y contrato PHP ejecutado sobre fixture Python, incluyendo errores aritméticos, duplicados, vencimiento, permisos y guard de administrador en entorno aislado. CI valida overlays separados y combinados. Se escribieron tests antes de cada implementación, pero no se observó red/green ni ejecución local en esta sesión; nuevo CI pendiente. No se ha probado render de datos en un navegador WordPress ni integración con un publicador periódico real. MKT-04 CI pasó (46343370428).
