# BIF-02A — Entrega del censo verificado al embudo

Estado: implementación offline inicial. NO-GO para captura real. Continúa BIF-01, no duplica ni sustituye INT-18.

## Reutilización

INT-18 ya implementa captura acotada con BridgeArchive, marcadores de intento, reanudación de persistencia sin nueva consulta y auditoría multiventana (PR #72). Los censos locales sintéticos usan LocalCensus/LocalReceipts, admisión gestionada y verified_round (PR #93/#94). No se cambian estos límites ni se habilita el runner de proveedor.

BIF-02A añade intelligence.bif_capture.prepare_fixture(census, now=epoch_utc): revalida un censo sintético cerrado mediante verified_round y devuelve un CaptureBatch inmutable en memoria. El ledger persistente sigue siendo la fuente de verdad; reabrirlo y reconstruir el lote no solicita páginas. La entrega no necesita descargar/subir archivos JSON. Cada fila conserva identidad, timestamp, digest de página y payload canónico original; fields() devuelve una copia. El digest del lote vincula estado y recibos verificados. No se convierte base_price en costo, ni stock reportado en autorización comercial.

El límite inicial es 100 observaciones; un lote mayor falla sin truncamiento. El censo subyacente debe cerrarse explícitamente y puede terminar en página parcial/vacía o techo de páginas. Ambos conservan coverage_verified=false, provider_total_verified=false, global_snapshot=false. No se acepta censo abierto, intento incierto ni evidencia corrupta. El único modo expuesto por el adaptador es synthetic; no es una API de autenticación ni un permiso comercial.

## Pruebas

Desde la raíz, en checkout aislado:

    PYTHONPATH=services/intelligence python3 -m unittest discover -s services/intelligence/tests -p 'test_bif_capture.py' -v

Seis pruebas: replay/digest/inmutabilidad, techo parcial, terminal vacío, censo abierto o incierto, corrupción, límite sin truncamiento. Usan LocalReceipts y LocalCensus reales con datos fixture; no se mockea la verificación para el camino positivo. CI y ejecución local pendientes al publicar. No afirmar que se capturaron 100 productos reales ni que se verificó toda la suite.

## BIF-02B pendiente / puerta real

1. Confirmar entorno aislado, versión endurecida de Dropify, autorización de lectura, identidad/scope y controles de egreso; mantener los gates INT-15/18 y QA Guard intactos.
2. Probar inicialmente 2–3 páginas bajo ventana explícita; medir errores, latencia y respuestas del proveedor; no reintentar intentos ambiguos. Ampliar solo tras revisión, hasta una ventana de 10 páginas de 10 filas (máximo 100 filas, no garantía de 100 IDs). Mantener pausa mínima de 10 segundos y autorización de hasta 30 minutos. No automatizar concesión de nuevas ventanas.
3. Auditar los recibos contra BridgeArchive, cronología, hashes y cobertura. El adaptador observado futuro debe ligar el lote exactamente a esas páginas y fuente autorizada, no a todos los registros históricos de la tienda; no aceptar un modo observado declarado por el caller.
4. BIF-03 consumirá el lote in-process para normalizar y persistir identidad/deduplicación sin alterar las evidencias originales; datos sintéticos segregados. No conectar publicación, timers ni campañas hasta aceptación.

Sin AWS, proveedor, datos reales, secretos, nuevas solicitudes, deploy, ni cambios de WooCommerce. El PR de BIF-01 se amplía en la misma rama para reducir PRs; permanece draft.
