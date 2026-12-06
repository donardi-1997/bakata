# BIF MVP — auditoría as-built y registro de autorizaciones

Fecha: 2026-12-05. Revisión inicial en `main` `fb05d4de73714758aa3bd70a583df9b2747b74c0`;
revisión y rama de entrega sincronizadas con `origin/main`
`88ab5db86eb335195b1c5f9c7aef50ca63dd49fc`.
Los cambios desde `57310a3` tocaron BLV/BPR/pagos y evidencia de lanzamiento,
no rutas BIF. Foundation CI #47567418474 pasó en `88ab5db`.
Estado: **código sintético disponible; NO-GO para recomendaciones observadas o acciones comerciales**.
Revisión estática de repositorio y evidencias CI; no se inspeccionaron cuentas,
hosts, archivos de datos ni configuración activa y no se hicieron consultas externas.

## Resultado ejecutivo

BIF no está vacío ni necesita otro motor de scoring, economía o portafolio. Ya hay
un embudo persistente end-to-end para fixtures, tests de fallos y un handoff
estructural a BBA. La brecha es la **entrada de evidencia observada y autorizada**:
captura BIF real, identidad de variantes, comparables y demanda verificables,
costos desglosados revisados y política comercial aprobada. Sin esos insumos,
BIF correctamente deja el score nulo y el portafolio bloqueado.

PR #157 (BIF) y #158 (BBA) están fusionados. PR #169 sigue draft y no está en
`main`: añade trazabilidad a la vista sintética, no captura fuentes, calcula un
score ni crea una recomendación observada. Full CI #47564223342 pasó en el head
de PR #169 (`7051f9f`); Foundation checks #47565484676 pasó en `main`
`42eafb2`. Foundation #47566194435 también pasó en el `main` vigente `57310a3`.
El PR #169 está detrás de `main`; no se infiere integración por sus checks.
En esta base, `docs/bif-09-dashboard.md` y `docs/bif-14b-acceptance.md` todavía
contienen estados históricos de CI/PR; no usarlos como estado actual. La
actualización de esos registros está propuesta en PR #169, también sin integrar.

## Inventario actual

| Etapa | Lo que existe y se reutiliza | Límite para el MVP observado |
|---|---|---|
| Captura e historial | `bif_capture.prepare_fixture` revalida recibos cerrados de INT-18; `bif_catalog.ingest_fixture` persiste en `LocalHistory`, con deduplicación, replay, conflictos y observaciones históricas. | Ambos exigen modo sintético. No hay entrada BIF observed-mode ni conexión BIF al capturador Dropify. Censo BIF: tope 100 filas. |
| Paginación e identidad | `bif_catalog.snapshot_pages` crea una lectura SQLite consistente, hasta 10 páginas de 100; `bif_orchestrator.plan` deduplica entre páginas y asigna un cupo global de investigación. | Es paginación de historial local, no sincronización remota incremental. IDs actuales `synthetic:dropify:7:<id>`; no prueban tienda, variante ni identidad global. |
| Filtrado | `bif_filter` aplica reglas versionadas, flags de calidad y orden operativo reproducible. El valor inicial es stock reportado mínimo 5 y cupo de investigación 20. | El orden por stock/recencia/ID es prioridad de investigación, no score de demanda, utilidad ni recomendación. La política no está calibrada comercialmente. |
| Mercado | `bif_market` recibe `FixtureSearch`/`FixtureListing` en memoria; reutiliza `market_matching` y cuantiles. Exige evidencia acotada y no hace red. | BIF-05A es sintético. No está conectado a `market_run` ni a fuentes reales. Precio/cantidad de anuncios no prueba demanda. |
| Fuentes comerciales existentes | `market_run` reutiliza adaptadores VTEX, Shopify y WooCommerce; guarda recibos y emparejamientos. `market_dropi` lee en modo read-only un `BridgeArchive` y limita datos a 24 h. | `market_run` aún carga candidatos JSON y costos CSV; no es el productor BIF persistente. El registro `market_sources` refleja observaciones técnicas al 2026-12-01, no permiso legal/operativo ni autorización BIF actual. Fuentes `blocked` no se eluden. |
| Economía unitaria | BIF-06A enlaza seis campos de `FixtureCosts` al digest de mercado y reutiliza `scoring.UnitEconomics`. Costos faltantes conservan `unknown`; márgenes no positivos se bloquean. | Solo fixtures COP. `other_cost_minor` agrega rubros; no hay hechos comerciales desglosados de COD, intentos fallidos, devoluciones parciales o impuestos. El `base_price` del proveedor no es COGS. |
| Scoring | Existe `scoring.evaluate` (`int06-v1`): rentabilidad 25%, demanda 20%, fiabilidad del proveedor 15%, logística 15%, publicidad 10%, diferenciación 10% y devoluciones 5%. Requiere 100% de cobertura para un total; faltantes no se convierten en score. | BIF-06A sigue sin un score comercial. El nuevo contrato `bakata-bif-screening-v1` proyecta componentes y motivos con score nulo, cobertura 0 y `insufficient-evidence`; no fabrica observaciones ni aplica una penalización de confianza no calibrada. |
| Precio y campaña | Reutilizables: `competitive_pricing` para cotizaciones comparables revisadas; `campaign_economics` para escenarios explícitos de venta retenida, entrega fallida y devolución, CPA por pedido colocado, gasto fijo y pérdida máxima. | Los mixes base/estrés son supuestos, no tasas observadas. El modelo de campaña usa costos agregados; requiere separar y conciliar cada cargo una sola vez. No controla publicidad real ni caja/settlement. |
| Selección y presupuesto | `bif_portfolio` reutiliza `experiment_portfolio` y ledger presupuestario hipotético; exige score, referencias y políticas explícitos. Score ausente bloquea. | BIF no produce por sí mismo un score listo para selección. Presupuesto y caps son hipotéticos; no autorizan piloto ni reservan capital real. |
| Experimento y aprendizaje | BIF-10/11/12 mantienen propuesta, revisión append-only, presupuesto, resultados y aprendizaje fixture; hay ledger y reconciliación con límites. | Actores y cohortes no son observados ni autenticados; no existe aceptación humana BIF-11 observada ni cohorte ICO/BAA/MKT enlazada. |
| BBA | `bif_integration.build_agent_inputs` valida identidad, orden, policy de gasto cero, score nulo, dominios faltantes y el gate `bakata-bba-run-v2` por candidato. BBA preserva el gate en contexto/resumen `v2` y herramientas; no invoca Bedrock. | No se reconcilia texto libre de salida BBA contra una decisión económica, y los agentes no pueden autorizar operaciones. La versión `v1` sigue aceptada para compatibilidad de fixtures. |
| Panel | La proyección privada `bakata-bif-view-v2` muestra `int06-v1`, `insufficient-evidence`, 0% de cobertura y no elegibilidad, además de prioridad de investigación y procedencia sintética. PHP conserva las formas compacta y enriquecida de `v1`, y valida las variantes `v2` con y sin la procedencia agregada. | Ni el panel ni PR #169 hacen que la evidencia sea auténtica o comercial. Aceptación de navegador BIF y despliegue/overlay siguen separados y bloqueados. |

No se propone duplicar `scoring`, `market_matching`, `UnitEconomics`,
`competitive_pricing`, `campaign_economics`, `experiment_portfolio` ni los
ledgers de revisión/aprendizaje. Primero debe cerrarse cómo se proveen y revisan
sus entradas; después se enlazan con contratos y referencias, sin una segunda
rúbrica o base de pedidos.

## Auditoría de cobertura de pruebas existente

Las pruebas que cubren varios fallos solicitados ya existen, pero son de fixtures
y contratos; no prueban calidad de un proveedor real:

| Riesgo | Cobertura existente |
|---|---|
| Evidencia incompleta / ausencia de costo | `test_bif_catalog.py` (`test_partial_missing_is_not_zero`), `test_bif_economics.py` (`test_missing_costs_never_default_to_zero`), `test_bif_experiments.py` (`test_missing_inputs_remain_missing`). |
| Margen negativo / redondeo | `test_bif_economics.py::test_negative_margin_and_rounding`. |
| Duplicados / conflicto / replay | `test_bif_catalog.py::test_identity_replay_and_reopen`, `test_digest_mismatch_and_conflicting_round`; `test_bif_filter.py::test_duplicate_identity_fails`. |
| Stock/captura vieja, futura o ausente | `test_bif_catalog.py::test_unknown_stale_and_future`; `test_bif_filter.py::test_stock_and_data_quality` y `test_future_and_unknown_flag`. |
| Handoff BIF↔BBA inconsistente | `test_bif_integration.py::test_bba_output_contract_and_mutations` altera score, identidad, dominio, duplicados, presupuesto y autoridad, y espera rechazo. |

La última prueba valida **entrada al adaptador**, no consistencia entre dos
recomendaciones: hoy BIF no consume una recomendación comercial de BBA. Antes de
añadir ese test hay que aprobar un esquema de salida, autoridad, evidencia
obligatoria y regla de resolución de conflicto. La suite conjunta del PR #169
ejecutó 106 tests BIF con el paquete BBA montado read-only, sin skips; el run
Full CI #47564223342 pasó sus seis lanes. No implica aceptación de fuentes reales.

## Decisiones que requieren aprobación del propietario

La decisión documentada del 2026-11-26 selecciona **Dropi como proveedor candidato
y Dropify como ruta WooCommerce**, no concede permiso para consultar, instalar o
activar el conector. La auditoría estática Dropify 4.7.3 reporta, entre otros
hallazgos, una ruta con verificación TLS desactivada; no ejecutar esa versión ni
eludir el bloqueo. No se solicitan ni se deben pegar tokens o credenciales.

| Decisión | Aprobación/dato no secreto requerido | Comportamiento mientras falte |
|---|---|---|
| Fuente de catálogo/costo/stock | Confirmar si se autoriza **un archivo sanitizado ya aprobado** (preferido, sin egress) o una lectura one-shot desde una fuente/sandbox aislado; indicar proveedor, tienda/scope, campos permitidos, ventana, máximo de páginas/filas, retención y operador. Confirmar versión/build corregido si la ruta depende de Dropify. | BIF-02B no implementado; cero consultas, cero instalación y ninguna sincronización programada. |
| Fuentes de mercado | Lista allowlist de hosts/métodos autorizados, revisión de términos, destino geográfico para cotizaciones, cuota/ritmo y vigencia. Confirmar cuáles entradas de `market_sources.py` desean volver a evaluar; el estado del 1 de diciembre no es autorización actual. | Solo fixtures. No usar fuentes bloqueadas ni interpretar cotizaciones como demanda. |
| Identidad y calidad | Campos autoritativos para ID de producto/variante, GTIN/EAN, marca, moneda/exponente, disponibilidad y timestamp. Definir resolución humana de variantes/conflictos. | Identidad ambigua, moneda desconocida o stock stale mantiene candidato en revisión/bloqueado. |
| Costos completos COP | Evidencia por SKU/variante y vigencia de COGS, envío por municipio, cargo COD/recaudo, costo de entrega fallida/rechazo y recuperación, devolución/reembolso y recuperación, comisión fija/variable, impuestos/retenciones aplicables y gasto/costo fijo de prueba. Indicar fuente y responsable de cada cifra; cero solo si es un valor explícito revisado. | No margen, precio mínimo rentable, CAC/CPA objetivo ni presupuesto recomendados desde datos parciales. No doble contar reserva y pérdida de devolución. |
| Demanda y scoring | Fuente/definición/ventana de señales de demanda y cohorte madura; aprobar `int06-v1` sin cambios o definir revisión versionada, frescura, cobertura/confianza, penalizaciones, criterios de bloqueo, umbral de score y margen mínimo. | Sin inventar demanda ni pesos. Solo score completo con evidencia suficiente; score no es probabilidad. |
| Primer experimento | Unidades máximas (puede ser cero), geografía y duración/madurez, límite de gasto directo y pérdida máxima por SKU/cartera **por separado**, regla de paro, aprobador humano y si BBA solo explica o puede proponer ranking. | No seleccionar productos para venta, no publicar, no gastar, no pedir ni invocar BBA/Bedrock. |

Una exportación aprobada puede llegar por el canal privado ya usado por el operador;
el repositorio y el chat solo deben recibir un fixture anonimizado y sin tokens,
clientes, direcciones ni otros datos personales.

## Procedimiento propuesto para una primera lista de prueba

Es una secuencia de **preparación y recomendación**, no autorización de venta:

1. Registrar las aprobaciones anteriores y congelar fuente, scope, as-of, política
   y límites. Sin aprobación, terminar con `NO-GO`.
2. Ingerir una captura acotada por el mecanismo autorizado, conservar recibos,
   páginas, hashes y timestamps; hacer replay idempotente. No iniciar scheduler.
3. Normalizar por fuente/tienda/producto/variante; deduplicar y poner conflictos,
   moneda sin resolver, stock desconocido/stale y variantes ambiguas en revisión.
4. Emparejar competencia por GTIN idéntico o revisión humana existente; excluir
   explícitamente las fuentes no autorizadas. No llamar demanda al conteo/precio.
5. Recalcular economía con costos completos y referencias frescas. Separar
   retained-cost de pérdidas de rechazo/devolución según IC-01, para evitar doble
   conteo. Si falta un cargo, dejar métrica desconocida y no recomendar.
6. Evaluar la rúbrica aprobada en un mismo instante/política; listar componente,
   referencia, vigencia, puntaje y motivo. No completar coverage ni elegir un
   umbral automáticamente.
7. Ordenar solo candidatos completos y elegibles, mostrar también bloqueos y
   motivos; permitir **cero** candidatos. Proponer el lote dentro de caps ya
   aprobados y someterlo a revisión humana independiente.
8. Congelar propuesta, escenarios base/estrés, métricas y criterios de detención;
   obtener una autorización nueva y separada antes de cualquier operación real.

Los valores ilustrativos `100 IDs`, `20 investigados`, `3–5 candidatos` y
`publicidad 0 COP` de BIF-01 no son política aprobada ni objetivo mínimo.

## Siguiente gate

El trabajo de código siguiente queda condicionado a las aprobaciones de la tabla:
primero adaptador BIF-02B/03B para **solo la fuente y campos autorizados**;
después integración de mercado 05B y costos/scoring 06B sobre motores existentes;
finalmente contrato de recomendación BBA, panel de evidencia y pruebas de
consistencia, sin actor comercial. Hasta entonces, la salida válida es sintética
o `insufficient evidence`, nunca un producto recomendado para venta.

## Seguimiento de implementación — 2026-12-05

El responsable autorizó una captura *one-shot* de hasta 100 filas por los
conectores existentes, investigación de fuentes públicas permitidas y uso
provisional de `int06-v1` solo como rúbrica de investigación. No autoriza
sincronización recurrente, compras, publicaciones ni campañas.

Se añadió una ruta independiente en `market_run`: puede leer candidatos
directamente de un `BridgeArchive` existente, en SQLite de solo lectura, con
paginación, deduplicación por ID/observación más reciente y referencias de
captura (tienda, timestamp, SKU, stock, aprobación y SHA-256). El panel de radar
expone esa procedencia y sigue aceptando el contrato `v1` previo. La ruta rechaza
`--commercial-db` para no etiquetar una captura Dropi como el CSV histórico. Se
documentó el comando de uso en `docs/market-intelligence.md`.

La captura real no se ejecutó: este checkout no contiene un archivo puente ni un
wrapper de operador; la configuración descrita en INT-18 exige staging aislado,
build catalog-only, WP-CLI y autorización de tienda verificables, y excluye
`dev`/producción. No se consultaron proveedores ni fuentes públicas durante esta
implementación.

Esto no cambia el embudo BIF a modo observado: el adaptador de `market_run` es
solo la ruta de investigación existente; no asigna score `int06-v1` ni mide
demanda. El contrato BIF→BBA ahora transporta el gate de evidencia, pero no una
selección de producto ni la conciliación de texto de agente. Sin señal de demanda,
equivalencia y costos completos (incluidos COD, rechazos, devoluciones, impuestos
y publicidad) la salida permanece `insufficient evidence`; no se elabora una
selección de tres productos a partir de fixtures o datos parciales.

En este incremento, el handoff BIF→BBA lleva un gate por candidato versionado:
`int06-v1`, componentes sin revisar, motivos de faltantes, cobertura cero, score
nulo y `eligible_for_test=false`. BBA valida y expone el mismo gate a sus agentes
y en el resumen determinista; el panel PHP muestra `insufficient-evidence` y
mantiene compatibilidad con proyecciones previas `v1`. Esto mejora la trazabilidad
y bloquea puntajes inconsistentes, pero no es un score, selección, conciliación
de texto generado por agentes ni recomendación comercial observada. Los fixtures
de mercado/costos siguen sintéticos.

Verificación del cambio de BridgeArchive en SHA
`08e4c1593383d6948033daec46d1a801b77e3a1e`: 130 pruebas de market/marketing
pasaron en contenedor Linux; lint de `MarketSnapshot.php` y `MarketPanel.php`
pasó; ambos chequeos Compose pasaron. `bci affected --plan-only` pidió Full CI
por rutas compartidas. `python scripts/bci.py fast` en el host se detuvo al faltar
`node.exe`; el test Node equivalente pasó en contenedor. Full CI #47571774924
pasó en seis lanes y gate `checks` para ese SHA; #174 sigue draft, sin integrar.
Esa evidencia no valida el gate `int06-v1` descrito arriba; su Full CI para el
head nuevo queda registrada en PR #174.
