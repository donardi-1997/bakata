# Inteligencia de mercado semanal

Fecha: 2026-12-01. Objetivo: responder cada semana, solo con evidencia verificable, qué candidatos conviene vender, a qué precio, con qué margen, competencia, techo publicitario y riesgos. Lo desconocido se informa como desconocido.

## Componentes (`services/intelligence/intelligence/`)

| Módulo | Función |
|---|---|
| `store_probe.py` | Fetcher educado: solo HTTPS, `robots.txt` (RFC 9309: 4xx = sin reglas; 5xx/red = prohibido), `Crawl-delay`, ≥5 s por host, presupuesto de peticiones, tope 4 MiB, sin redirecciones a otro host, User-Agent genérico sin datos personales. Sondeo de vías de lectura por tienda. |
| `listing.py` | Extractor JSON-LD enriquecido (GTIN con dígito de control, marca, modelo, Offer/AggregateOffer, disponibilidad). Separado de `extraction.py`, que respalda contratos existentes. |
| `market_sources.py` | Registro de fuentes con estado observado (`usable`/`pending`/`blocked`), motivo, fecha, ritmo y evaluación 1-3 de cobertura, calidad, estabilidad, acceso y utilidad. |
| `market_adapters.py` | Búsqueda VTEX, búsqueda predictiva Shopify, catálogo Shopify `products.json` (≤4 páginas) y Store API de WooCommerce. Solo se guarda el SHA-256 de cada respuesta. |
| `market_matching.py` | Prefiltro conservador: **confirmado** solo por GTIN idéntico; **rechazado** por GTIN distinto, marca distinta, atributo medido en conflicto (>10 %) o similitud insuficiente; **probable** con alta similitud y todas las palabras definitorias. Complementa `matching.py` (revisión humana con `approve_pair`), que no se modificó. |
| `market_economics.py` | Cuantiles de precio, precio mínimo viable, contribución, margen, CPA máximo (= contribución) y ROAS de equilibrio (= precio ÷ contribución) en p25/mediana/p75. Sin costo de proveedor **y** envío no calcula nada. |
| `market_store.py` | SQLite propio (`application_id` BKMK): ejecuciones, búsquedas (recibos con hash), listados por ejecución y decisiones de emparejamiento. |
| `market_run.py` / `market_report.py` | Ejecución semanal y reporte Markdown en español. |

## Fuentes evaluadas (observación 2026-12-01)

| Fuente | Estado | Motivo verificable |
|---|---|---|
| MercadoLibre | bloqueada | `api.mercadolibre.com/robots.txt` no permite la búsqueda a bots. Vía legítima: app oficial de desarrollador (OAuth) registrada por el titular de la cuenta. |
| Falabella | pendiente | JSON-LD con marca pero `offers: []` y `gtin13: "null"`; el precio se carga en el cliente. Sin precio verificable por datos públicos permitidos. |
| Éxito | bloqueada | HTTP 403 en endpoints públicos (protección anti-bot). No se elude. |
| Homecenter | pendiente | Sitemap accesible; el HTML servido no trae JSON-LD de producto. |
| Alkosto / Ktronix | pendientes | Sitemap accesible; la URL termina en el EAN (útil para emparejar por GTIN) pero sin precio en JSON-LD. |
| Olímpica, Pepeganga, Easy | utilizables | Búsqueda pública VTEX permitida: precio, precio de lista, stock, marca, EAN y vendedor del marketplace. |
| Flamingo | utilizable | Búsqueda predictiva Shopify permitida; incluye vendedores terceros. |
| Hogarizado, NovaShop, MinaVirtual, HitColombia, TheClickShop | utilizables | `products.json` público de Shopify permitido: tiendas colombianas de pago contra entrega (competencia directa). |
| Josvim | utilizable | Store API de WooCommerce pública. |
| Nuvitecno, Mercador | bloqueadas | HTTP 429 (límite de frecuencia); no se reintentó. |
| Smartjoys | bloqueada | HTTP 202 de desafío en todos los endpoints; no se elude. |
| Jumbo, Metro | bloqueadas | `robots.txt` con error de servidor: se asume prohibición total. |
| Panamericana | bloqueada | Búsqueda VTEX prohibida por `robots.txt`. |

## Resultados reales

| Ejecución | Fuentes | Consultas | Listados | Probables | Candidatos con precio |
|---|---|---|---|---|---|
| 1 | 4 | 160/160 ok | 623 | 42 | 14 de 40 |
| 2 | 10 | 206/206 ok | 1.129 | 30 | 10 de 40 (regla más estricta tras auditoría) |

La auditoría de la ejecución 1 encontró un falso positivo (espejo de pared emparejado con espejo de maquillaje); desde entonces, en nombres de ≤4 palabras clave se exigen todas. Ejemplo de hallazgo de la ejecución 2: el set de 12 utensilios de silicona se vende a $35.000 en HitColombia y a $45.900 con vendedores terceros en Olímpica; mediana de mercado del candidato $71.900 (8 precios, 3 fuentes, competencia alta, dispersión >2x por kits distintos).

**Margen, CPA y ROAS: desconocidos para los 40 candidatos.** Ninguno tiene costo de proveedor ni envío revisados (`product-candidates.json` no los trae y Dropi no ofrece API). Para calcularlos, completar `research/market/costs-template.csv` con el precio de proveedor que muestra Dropi y el costo de envío, y ejecutar con `--costs`. La demanda tampoco se mide: las fuentes no publican ventas; la presencia en tiendas es solo un indicio.

## Operación semanal (local, coste 0)

```powershell
docker run --rm -u 1000:1000 -v "<repo>\services\intelligence:/src:ro" -v "<repo>\research:/research:ro" -v "<datos>:/out" `
  -e PYTHONPATH=/src python:3.12-slim sh -c "python -m intelligence.market_run --db /out/market.sqlite `
  --candidates /research/catalog/product-candidates.json --costs /research/market/costs.csv --limit 40 `
  --out /out/report.json && python -m intelligence.market_report /out/report.json --out /out/report.md"
```

Duración observada: 221-262 s. Los datos de ejecución (SQLite, informes) se guardan fuera de Git. Cada ejecución compara precio y disponibilidad con la anterior.

## Pendientes

- Costos de proveedor y envío (acción del responsable; plantilla incluida).
- MercadoLibre: registrar app oficial de desarrollador si se quiere esa fuente.
- Publicación automática del reporte al panel de WordPress (siguiente bloque).
- Las coincidencias probables deben confirmarse con el flujo de revisión existente (`matching.approve_pair`).
- Revisar términos de servicio de cada fuente antes de aumentar frecuencia.
