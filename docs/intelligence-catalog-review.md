# INT-16A — Mesa de revisión de catálogo (preparación de INT-15H)

PR #59 integrado; validación de rollback y Foundation checks del PR aprobadas. No se ha sustituido Dropify en dev ni capturado el catálogo remoto. Esta mesa adelanta el trabajo de revisión sin depender del acceso al proveedor.

## Flujo de una página

1. Solo con autorización y controles de INT-15D/G, obtener una captura de una página del conector.
2. Archivar en BridgeArchive mediante el comando existente (JSON privado, operador explícito).
3. Usar el SHA-256 de página devuelto por ingest:

    cd services/intelligence
    python3 -m intelligence.catalog_review --db /ruta/privada/bridge.sqlite --page-sha256 HASH > /ruta/privada/catalog-review.json

4. Entrar en Bakatá Intelligence > Revisión de catálogo como administrador. En modo manual, cargar JSON, revisar procedencia declarada, antigüedad, tipo, SKU, precios, existencias y filtros. Eliminar vista cuando termine.

El exportador abre SQLite en modo de solo lectura y reconstruye la página a partir de sus observaciones y procedencia. No conserva el JSON crudo original, ni su orden, por lo que la huella de origen es una referencia archivada, no una firma de la exportación. Se comprueba consistencia de esquema, identidad y recuentos. No se accede a credenciales ni al proveedor. Se preservan cadenas decimales, ceros iniciales y desconocidos. La UI acepta únicamente el formato compacto emitido; se rechazan campos adicionales y duplicados mediante reserialización exacta. La estructura no certifica autenticidad ni permiso de captura: no cargar datos de origen desconocido.

La vista es individual por usuario y sitio, con transient 15 minutos y eliminación explícita; puede quedar temporalmente en base/cache/backup. No se registra en medios. Sin endpoints REST, acciones de comercio, puntuaciones, márgenes, vínculos de evaluación o aprobación durable. Precios base y sugeridos no son costos finales ni se supone moneda. Stock positivo no es disponibilidad vendible. Capturas antiguas quedan marcadas, no convertidas en datos actuales. Solo una página (hasta 20 filas); no promete cobertura, no unifica tiendas.

CI añade pruebas de exportación read-only, contrato PHP y navegador real en WordPress con datos sintéticos. No habilita captura ni modifica el plugin Dropify activo. Próximo paso: aprobación de ventana/egress para INT-15H y después revisión de costos independientes y vinculación de evaluaciones; ninguna publicación automática.

## Publicación local de proyección (opt-in, sin activar)

El modo `BAKATA_CATALOG_REVIEW_AUTO=1` hace que WordPress lea únicamente `/run/bakata-catalog-review-view/catalog-review.json`, con permiso de solo lectura, máximo 256 KiB y antigüedad de publicación máxima de 15 minutos. No usa la base BridgeArchive ni credenciales. Si el archivo falta, vence o no valida, la vista queda vacía; no vuelve a un transient antiguo. En este modo los POST manuales de carga y limpieza del archivo de catálogo reciben 409. El expediente de rentabilidad adjunto por `ProfitabilityPanel` es otro flujo independiente y sigue siendo manual.

Un operador local puede publicar una página archivada explícita con `python3 -m intelligence.catalog_review_publish --db /ruta/privada/bridge.sqlite --page-sha256 HASH --directory /run/bakata-catalog-review-view`. El escritor abre SQLite de solo lectura, exporta un objeto minimizado, exige scope de tienda estable y evita retroceder la fecha de captura; reemplaza el archivo atómicamente con modo 0640. El directorio de salida debe existir, ser absoluto, confiable y escribible solo por el publicador. Montar exclusivamente ese directorio de proyección como volumen read-only, fuera del web root; jamás montar SQLite, configuración o backups en WordPress.

Este cambio no programa capturas ni elige páginas por cuenta propia. El hash de página debe provenir de un archivo ya autorizado; no consultar Dropi/Dropify, no instalar timer, no habilitar Compose overlay ni configurar host real sin autorización independiente. El fallback manual permanece por defecto. La marca de 15 minutos refleja la publicación local, no convierte una página archivada en catálogo completo o vigente.
