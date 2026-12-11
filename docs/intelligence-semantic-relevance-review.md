# Revisión offline de relevancia semántica (piloto)

No es INT-14 (calibración de scoring comercial). No consulta proveedores, no modifica umbrales ni autoriza equivalencia. Requiere una exportación privada del catálogo persistente obtenida mediante el botón autenticado de Intelligence; no usar SQL directo ni copiar datos a GitHub. Si el exportador todavía no está desplegado en un entorno autorizado, detener el piloto real. No refrescar artificialmente las fechas.

## Protocolo exploratorio

Preparar hasta 50 consultas explícitas en español, inglés, portugués y alemán, incluyendo variantes, productos parecidos y búsquedas sin equivalente conocido. Elegirlas antes de ver los resultados. Registrar idioma y las pistas traducidas con referencia. No inferir identidad comercial a partir de título. El siguiente JSON es ficticio:

```json
[{"language":"en","query":{"query_ref":"fixture-1","title":"Portable electric vacuum pump","aliases":[]}}]
```

Usar un checkout revisado, directorio privado 0700, umask 077, modelo ONNX verificado y el mismo entorno de dependencias del benchmark. Ejecutar sin red, con límites de recursos y una sola evaluación concurrente. No instalar en producción. El ejemplo supone que el operador ya estableció ese aislamiento.

```sh
export PYTHONPATH=services/intelligence
python3 -m intelligence.semantic_relevance_review collect --catalog /ruta/privada/catalog.json --cases /ruta/privada/cases.json --model-dir /ruta/privada/model > /ruta/privada/pool.json
python3 -m intelligence.semantic_relevance_review template --packet /ruta/privada/pool.json > /ruta/privada/judgments.json
python3 -m intelligence.semantic_relevance_review score --packet /ruta/privada/pool.json --judgments /ruta/privada/judgments.json > /ruta/privada/report.json
```

Entre template y score, revisar cada par consulta/candidato con evidencia independiente. Pool contiene identidades, fechas, digest, título y tienda para revisión local. No publicar. El orden del pool es por identidad; evitar mirar rankings durante etiquetado. relevant = candidato pertinente para revisión de equivalencia, no equivalencia confirmada; irrelevant = candidato descartado con evidencia suficiente; uncertain = evidencia insuficiente. Dejar uncertain si faltan medidas, modelo, imágenes u otros atributos determinantes. Las etiquetas se vinculan a bytes exactos del pool, no autentican identidad del revisor. Se pueden omitir pares sin revisar; jamás cuentan como negativos.

Compara lexical y hybrid-0.70/0.75/0.80/0.85 sobre el mismo snapshot, hasta 20 candidatos por método. El umbral limita el canal semántico, no el léxico. Reporta recuentos y cobertura de juicio, precisión entre juzgados y cotas sobre resultados retornados, y recall macro relativo a positivos conocidos del pool para k=5,10,20, global y por idioma. No es recall absoluto sobre todo el catálogo; consultas sin positivos conocidos no tienen recall definido. No confundir precisión entre juzgados con precisión sobre resultados sin revisar. Las tasas son descriptivas; no se selecciona automáticamente umbral. No se certifica ausencia de equivalente.

Tras explorar el conjunto de desarrollo, congelar por escrito un umbral y criterios, y evaluar un conjunto independiente de familias de producto y consultas nuevas sin reusar los casos de ajuste. Este módulo no verifica la independencia, ni tiene acceso a atributos que no estén en la exportación. No certifica precisión comercial ni producción. Pruebas con encoder sintético; medir tiempo y memoria reales antes de usarlo sobre el catálogo completo.
