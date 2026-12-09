# Compatibilidad de manifiestos y rehearsal WP/DB

## Contrato consolidado

Control (`docs/control-runtime-activation-contract.md`) e Intelligence
(`services/intelligence/intelligence/composite_runtime.py`) ya identifican la
release mediante los bytes de `runtime-manifest.json`, schema
`bakata-composite-runtime-v1`, source commit, BPR, assets auxiliares e inventario
ordenado con tamaño/hash. No se modifica ese formato ni la release existente.

El contrato de infraestructura propuesto en #366 usaba el mismo schema para un
objeto distinto y exigía `release-manifest.json`. Se corrige su discriminador a
`bakata-composite-runtime-contract-v1` y su referencia al manifiesto existente.
La ruta del archivo del contrato se conserva; no está instalado en PROD.

`verify_release()` reutiliza el verificador compuesto cuando existe ese
manifiesto, sin fallback legacy ante errores. Se reutiliza la gramática de
Intelligence y la comprobación completa del árbol inmutable existente:
identidad SHA/digest del directorio, bytes y tamaños, permisos 0444/0555,
custodia, enlaces e inventario exacto. No se escribe un segundo manifiesto.
Límites locales de lectura: 16 MiB por archivo y 256 MiB por payload compuesto.
El paquete del ejecutor debe incluir sus módulos de verificación y
`services/intelligence/intelligence/composite_runtime.py`; copiar solo el
archivo Python del ejecutor no basta. La instalación sigue pendiente de
ventana autorizada y revisión con Agente 1.

## Evidencia local reproducible

```sh
python3 scripts/test_bci_runtime_manifest.py
python3 scripts/test_bci_composite_runtime.py -v
BAKATA_WP_DB_REHEARSAL=1 python3 scripts/test_runtime_wp_db_rehearsal.py
```

- 6/6 regresiones de manifiesto y 6/6 del contrato: aprobadas en WSL/POSIX.
- Rehearsal real WP/MariaDB: 1/1 aprobado en 37.695 s. **No es RTO de PROD.**
- Contenedores WP recreados:
  `0352f89657dde93a7829617f64b81c4d4890b74bb2d914d4c117671509fbd90a`,
  `941acb4c585d15a4a91bed39f913d874ba1caa3e9f31c33f5a13ef73cf29f05f`,
  `ce76ca5deeb233cb9add395417d06839dc7442267fdd5bb3705dc39fc497ed06`.
- Red nueva interna sin puertos publicados; imágenes WP y MariaDB fijadas por
  ID coincidente con PROD; CLI por ID local sin pulls. Credenciales sintéticas
  generadas en memoria, sin imprimirlas ni enviarlas al proveedor.
- Dos releases con manifiestos compuestos verificables y plugin MU sintético.
  Cada recreación resuelve `current`, verifica el árbol, inspecciona mounts e
  imagen y compara el hash del PHP realmente montado.
- Docker Desktop traduce el source WSL a su namespace privado; se acepta solo
  esa traducción comprobada contra el tipo de daemon, con hash ejecutado
  obligatorio. No se permite extrapolar esa excepción al host Linux de PROD.
- HTTP interno y DB devolvieron `{release:first,schema:1}`, luego
  `{release:second,schema:2}`. Tras rollback de código devolvieron
  `{release:first,schema:2}`: **partial-recovery**.
- Tras detener WP y restaurar el dump íntegro del DB desechable: HTTP devolvió
  `{release:first,schema:1}`. Los recursos exclusivos del test fueron limpiados.

El primer intento falló por exigir igualdad textual de paths que Docker
Desktop reescribe. Se diagnosticó y añadió comprobación explícita del daemon,
namespace y bytes, sin relajar la validación aplicable a PROD.

## Límites y NO-GO

La “migración” es una opción sintética de WordPress, no una migración de tablas
de WooCommerce ni HPOS. La prueba acredita persistencia de datos y restauración
real del DB desechable; no garantiza rollback de datos comerciales activos.
No instala WooCommerce, no crea pedidos, no prueba pagos ni proveedores.
No prueba el adaptador SSM de PROD: este debe consumir la extensión de #376,
fijar Compose/identidades/volúmenes, controlar migraciones, poner el tráfico en
quiescencia y comprobar el runtime efectivo antes de cerrar el recibo.

No se ejecutó el adaptador en PROD ni se creó `current`. Mantener
`deploy_enabled=false` y `activation=false`. Antes de autorizar una única
ventana, Agente 1 debe confirmar paquete y adapter revisados; Agente 2,
identidad comercial y catálogo aprobado; Agente 4, cobertura autoritativa;
Agente 5, contratos HPOS/pagos y ausencia de mensajes/pedidos reales.
