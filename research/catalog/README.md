# Catálogo comercial — investigación

Este directorio contiene una preselección de investigación; no es una fuente de publicación ni de inventario.

- `product-candidates.*`: 96 candidatos y trazabilidad de evidencia.
- `supplier-mapping.json`: identificadores de proveedor observados, separados del identificador interno.
- `pricing-analysis.csv`: plantilla financiera deliberadamente sin márgenes cuando faltan costos verificables.
- `launch-assortment.json`: 15 artículos para validación prioritaria.
- `rejected-products.json`: exclusiones de riesgo.

Regenerar los archivos: `node research/catalog/build-catalog.mjs`. Antes de publicar un SKU, refrescar la validación de proveedor, costo, stock, logística, requisitos regulatorios y licencia de imágenes.
