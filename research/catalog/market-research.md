# Investigación de catálogo Bakatá

**Fecha:** 2026-11-26. **Cobertura:** 94 candidatos; ningún candidato es publicable todavía.

## Resumen ejecutivo

- **Mercado:** la CCCE reportó COP 27,3 billones y 131,6 millones de transacciones en 2025-I; Tecnología fue la categoría más dinámica. El cierre 2025 sitúa Tecnología en 17,3% del valor transado. Fuentes: [CCCE 2025-I](https://ccce.org.co/noticias/informe-trimestral-del-comercio-electronico-en-colombia-2025-i) y [CCCE cierre 2025](https://ccce.org.co/wp-content/uploads/2017/06/V2-1-PUBLICO-INFORME-DE-CIERRE-2025.pdf).
- **Prioridad:** hogar, tecnología, cocina y belleza concentran 48 de los 94 candidatos. La propuesta privilegia organización, conveniencia, demostración visual y bundles, no claims médicos.
- **Top 15 de investigación:** ver `launch-assortment.json`. Son preselecciones, no aprobaciones de compra ni publicación.
- **Evidencia Dropi:** se observaron 4 listados utilizables por interfaz autenticada: cámara 4K, repisas con toallero, linterna sumergible y cargador 12V. No se capturaron precio, costo ni stock.
- **Bloqueo:** no hay conector Dropi/WooCommerce en este repositorio y la sesión del catálogo dejó de cargar durante la investigación. Por integridad de datos, el resto queda `market_candidate_pending_dropi_match`.

## Puntuación

La puntuación es **provisional**. Rentabilidad recibe 0/25 hasta conocer costo, flete, comisión, impuesto, devoluciones y CAC; por ello ningún artículo alcanza Producto estrella. La evidencia y cada componente están en `product-candidates.json`.

## Finanzas

`pricing-analysis.csv` no calcula márgenes cuando faltan insumos verificables. Antes del lanzamiento, completar por SKU: costo Dropi, tarifa logística real, comisión pasarela, tratamiento tributario, reserva de devoluciones y CAC por canal. Luego: `margen bruto = precio - costo - logística`; `margen de contribución = margen bruto - pagos - impuestos - devoluciones - CAC`; `CAC máximo de equilibrio = precio - costo - logística - pagos - impuestos - devoluciones`.

## Riesgos y decisiones

1. No publicar ni sincronizar: esta investigación no cambia WooCommerce, inventario, pedidos ni precios.
2. Excluir productos con claims médicos, dispositivos de salud y productos adultos/ambiguos: ver `rejected-products.json`.
3. Confirmar derechos de imagen y ficha técnica antes de usar medios de proveedor.
4. Mantener identificadores internos separados de identificadores de proveedor en `supplier-mapping.json`.
5. Priorizar creativos demostrativos: antes/después funcional sin promesas no comprobadas, organización de espacio, receta corta, instalación o uso cotidiano.

## Estrategia de precio

No se proponen precios nuevos sin costos. Los precios ya visibles en Bakatá se conservan solo como referencia histórica, no como recomendación. Tras validar costos, fijar precio por escenario conservador/base/optimista y exigir margen de contribución positivo después de CAC.
