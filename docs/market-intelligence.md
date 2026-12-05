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

## Integración con componentes existentes

- **Archivo comercial y procedencia** (`storage.CommercialStore`): con `--commercial-db`, cada ejecución ingiere los candidatos como captura `AUTHORIZED_CSV` del archivo de investigación (#117) y los listados emparejados como captura `PUBLIC_LISTINGS` (tipo nuevo en `sources.py`/`commercial.py`, contrato estricto de 5 campos), una por fuente y ejecución, con `approval_ref` `owner-public-low-volume-2026-12-01` y caducidad de 90 días. El hash de cada respuesta cruda queda en `searches` del archivo de mercado.
- **Revisión de equivalencias** (`matching.compare` + `approve_pair` vía `CommercialStore.record_equivalence`): los pares probables/confirmados entran en `review_queue`. `python -m intelligence.market_review --db ... list` los muestra; `approve` exige evidencia explícita del candidato (GTIN o marca+modelo, referencia de evidencia) y `--variants-confirmed`. Una similitud de título nunca se aprueba; un GTIN distinto se rechaza. En la ejecución siguiente el par aprobado se informa como **confirmado** (`reviewed_equivalence`).
- **Motor de rentabilidad** (`scoring.UnitEconomics`): contribución y margen se calculan con el motor compartido (deducción variable redondeada hacia arriba, igual que Bakatá Core). El precio mínimo viable es el menor precio con contribución ≥ 0 según ese motor.
- **JSON-LD en ejecuciones**: para coincidencias probables sin GTIN se lee la ficha del producto (máx. 10 por fuente y ejecución, con robots y ritmo) y se toman GTIN/marca solo si hay un único `Product`; el precio nunca se toma de la ficha.
- **Scheduler existente (`jobs.JobQueue`) no reutilizado, por decisión de seguridad**: su esquema restringe `kind='fixture-snapshot'`, `succeed()` solo acepta ese resultado y su servicio corre con `network_mode: none`. Usarlo para consultas públicas exigiría relajar esas restricciones o dar red al contenedor aislado. La programación semanal usa `scripts/market-weekly.ps1`; las ejecuciones y sus recibos quedan en `runs`/`searches`.

## Datos de Dropi (decisión del responsable: costos y GTIN se toman de Dropi)

`market_dropi.py` lee en solo lectura el archivo `dropify_bridge` que producen las capturas autorizadas del conector Dropify/WooCommerce (`--dropi-bridge <archivo> --dropi-store <id>`, también `-DropiBridge/-DropiStore` en el script). Para cada candidato con ID de producto Dropi toma la última observación de ≤1 día: precio base reportado, precio sugerido y stock simple; si no, informa `no_dropi_id`, `not_captured` o `stale`. El panel muestra esos datos y el múltiplo *mediana de mercado ÷ precio base* solo si están frescos.

### Entrada directa desde el archivo puente

`market_run` puede tomar candidatos directamente del `BridgeArchive` persistente,
sin exportar ni cargar un JSON intermedio:

```sh
python -m intelligence.market_run --db /datos/market.sqlite \
  --dropi-bridge /datos/bridge.sqlite --dropi-store 7 \
  --limit 40 --bridge-offset 0 --costs /datos/costs.csv \
  --out /datos/report.json
```

La consulta del puente valida su `application_id`, abre SQLite en modo solo
lectura, selecciona la observación más reciente por ID y pagina por ID estable.
Cada candidato conserva tienda, fecha, SKU, stock y precio reportado, referencia
de aprobación y SHA-256 de la página. El precio base de Dropi no se convierte en
COGS ni precio de venta; sin costos revisados el margen, precio mínimo y CAC de
equilibrio siguen desconocidos. La búsqueda pública se mantiene separada y
limitada por los adaptadores/robots y sus cuotas.

Un run admite hasta 60 candidatos; para revisar hasta 100 capturados, usar
páginas sucesivas solo mientras el archivo puente no cambie entre ejecuciones.
No se inicia captura ni sincronización desde `market_run`. En modo directo se
rechaza `--commercial-db`: el contrato de procedencia de ese archivo aún atribuye
candidatos al CSV histórico y sería incorrecto reutilizarlo para Dropi. El SQLite
de mercado conserva los recibos de las búsquedas públicas. Este camino no conecta
todavía el embudo BIF sintético a modo observado, no calcula `int06-v1` y no
estima demanda: su resultado es investigación de precios/competencia, no una
selección automática ni recomendación comercial.

La proyección privada minimizada conserva ahora fecha UTC, SHA-256 de página,
referencia de aprobación, SKU, tipo y stock reportado de la captura Dropi. El
panel de solo lectura permite inspeccionar esos datos junto al estado de frescura;
también acepta proyecciones `v1` antiguas sin esas referencias. No cambia el
estado `insufficient evidence` cuando faltan costos, identidad equivalente o
señales de demanda.

Límites verificados:
- El conector no tiene API de Dropi; la captura requiere el WordPress con Dropify y la cuenta Dropi del responsable. El entorno dev (AWS) está inactivo por el pago pendiente, así que **aún no hay capturas reales**.
- Solo 4 de 94 candidatos tienen ID de producto Dropi (2213796, 347022, 2187425, 1829011).
- El contrato de la captura (`external_id, sku, title, type, base_price, suggested_price, simple_stock, categories, warehouse`) **no incluye GTIN ni marca**.
- Regla existente de `BridgeArchive.link_score`: el precio base reportado **no** se trata como costo de adquisición. Margen, CPA y ROAS siguen exigiendo un costo revisado (`--costs` o el vínculo revisado `link_score`) y el envío.

## Programación

Tarea de Windows `Bakata market weekly`: lunes 06:00, `scripts/market-weekly.ps1 -Publish -DataDir C:\Users\MSI\.bakata-market` (historial de ejecuciones copiado allí). El script arranca Docker Desktop si está detenido y falla cerrado si no está disponible.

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

Ejecución 3 (mediante `scripts/market-weekly.ps1 -Publish`): 206/206 consultas OK, publicada al panel. Detectó cambios reales de precio respecto a la ejecución 2, coincidiendo con la medianoche en Bogotá (05:00 UTC): p. ej. báscula Tezzio 5 funciones en Olímpica de $65.000 a $110.400 y cesto Rimax en Easy de $62.910 a $69.900. Conclusión operativa: los precios de grandes superficies varían a diario por promociones; comparar siempre mediana y precio de lista, y ejecutar a la misma hora cada semana.

Ejecución 4 (integración completa, `--commercial-db`): 225 peticiones `ok` (200 búsquedas, 6 páginas de catálogo, 19 lecturas JSON-LD). `CommercialStore`: 7 capturas con procedencia (candidatos `authorized-csv`, 6 fuentes `public-listings`), 70 observaciones. Cola de revisión: 30 pares pendientes, 27 con marca y 2 con GTIN (Sylvania en Easy). Resultado del enriquecimiento JSON-LD: Olímpica, Hogarizado y Pepeganga no publican JSON-LD de producto en la ficha; Flamingo y HitColombia aportan marca pero no GTIN. El GTIN útil proviene de las APIs VTEX (EAN) y de `barcode` en catálogos Shopify; para aprobar equivalencias falta el GTIN o marca+modelo del producto en Dropi.

**Margen, CPA y ROAS: desconocidos para los 40 candidatos.** Ninguno tiene costo de proveedor ni envío revisados (`product-candidates.json` no los trae y Dropi no ofrece API). Para calcularlos, completar `research/market/costs-template.csv` con el precio de proveedor que muestra Dropi y el costo de envío, y ejecutar con `--costs`. La demanda tampoco se mide: las fuentes no publican ventas; la presencia en tiendas es solo un indicio.

## Panel de WordPress (sin JSON manual)

`Bakatá Intelligence → Radar de mercado` (`MarketPanel`) es de solo lectura y no tiene formulario de carga. Lee `/run/bakata-market-view/market.json`, escrito por `intelligence.market_publish` de forma atómica (0640, directorio privado, sin symlink/hardlink, sin retroceso de ejecución). Se activa con `compose.market.yaml` (`BAKATA_MARKET_AUTO=1`, montaje de solo lectura). Vigencia: 8 días por `mtime` y `generated_at`. El contrato `MarketSnapshot` rechaza márgenes sin costos, URLs no `https`, estados desconocidos y campos extra. Verificado en local con la ejecución real 2: 40 filas ordenadas por evidencia, sin formularios ni errores de consola.

## Operación semanal (local, coste 0)

`pwsh -File scripts/market-weekly.ps1 -Publish [-Costs research/market/costs.csv]` ejecuta búsqueda, reporte y publicación; si un paso falla conserva la publicación anterior. Para programarlo (decisión del responsable, no se registró):

```powershell
$a = New-ScheduledTaskAction -Execute 'pwsh' -Argument '-File "<repo>\scripts\market-weekly.ps1" -Publish'
Register-ScheduledTask -TaskName 'Bakata market weekly' -Action $a -Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday -At 6am)
```

Ejecución manual equivalente:

```powershell
docker run --rm -u 1000:1000 -v "<repo>\services\intelligence:/src:ro" -v "<repo>\research:/research:ro" -v "<datos>:/out" `
  -e PYTHONPATH=/src python:3.12-slim sh -c "python -m intelligence.market_run --db /out/market.sqlite `
  --candidates /research/catalog/product-candidates.json --costs /research/market/costs.csv --limit 40 `
  --out /out/report.json && python -m intelligence.market_report /out/report.json --out /out/report.md"
```

Duración observada: 221-262 s. Los datos de ejecución (SQLite, informes) se guardan fuera de Git. Cada ejecución compara precio y disponibilidad con la anterior.

## Pendientes

- Costos de proveedor y envío (acción del responsable; plantilla incluida).
- MercadoLibre: descartada por decisión del responsable (la app oficial puede tardar meses).
- Las coincidencias probables deben confirmarse con el flujo de revisión existente (`matching.approve_pair`).
- Revisar términos de servicio de cada fuente antes de aumentar frecuencia.
