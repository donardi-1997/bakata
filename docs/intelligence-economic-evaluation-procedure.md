# Bakatá Intelligence — Procedimiento de la primera evaluación económica real del catálogo

Estado: **procedimiento operativo para la primera corrida económica sobre los
372 productos `apto` de etapa 1 con capas Pareto ya persistidas**. No publica
productos, no envía pedidos a proveedores, no gasta en publicidad y no modifica
WooCommerce: el flag `commercial_authorized` permanece `false` en cada registro
persistido de etapa 2.

Este documento ordena cómo leer, ejecutar y decidir con las salidas reales del
motor ya implementado. No introduce un segundo motor ni un score nuevo.

| Código | Archivo |
|---|---|
| Rentabilidad por escenario | `wp-content/plugins/bakata-core/src/Intelligence/CommercialProfitability.php` (`SCHEMA = bakata-commercial-profitability-v1`) |
| Persistencia, CLI y cola | `wp-content/plugins/bakata-core/src/Intelligence/CommercialStage2Store.php` (tabla `{prefix}bakata_stage2_result_v1`; esquema de configuración `bakata-stage2-config-v1` y registro persistido `bakata-stage2-result-v1`, BOS `bos-1.0.0`) |
| Runner sin WP-CLI | `scripts/run-bakata-stage2-eval.php` |
| Autoridad metodológica | `INTELLIGENCE-PRODUCT-SELECTION-METHODOLOGY.md` §3 (economía unitaria COD) y §8 (sensibilidad) |
| Contexto de la cola | `docs/intelligence-stage3-pilot-plan.md` §1 (cola persistida de etapa 2 sobre los 372 `apto`) |

Unidades del motor, sin excepción:

- Dinero: **enteros COP** (pesos). Nunca flotantes.
- Tasas: **enteros en puntos básicos (bps)**; `250 bps = 2,50 %`. La conversión
  a porcentaje es solo de presentación (`bps / 100`); la evidencia se conserva
  en bps.
- Redondeo único: `divRoundHalfUp(n, d)` — al entero más cercano, empates
  alejándose de cero — aplicado en cada multiplicación por bps y en cada
  división de valor esperado. El valor esperado por despacho redondea en
  **dos pasos** (§3): primero el valor por pedido entregado `A`, después el
  valor por despacho `E`. Un chequeo manual con esa regla reproduce el motor
  byte a byte.

---

## 1. Precondiciones

No se lee economía alguna si falta una precondición. Cada una se verifica con
la propia salida persistida, nunca con memoria del operador.

### 1.1 Etapa 1 acreditada (población de entrada)

- La población económica es el conjunto `stage1_status = apto` de etapa 1 a la
  `rules_version` vigente. El contexto de esta primera evaluación es **372
  aptos**; ese número se **verifica**, no se asume: se compara con
  `total_aptos_evaluated` de `summarize()` (§2.1) y con el `apto_count` de la
  simulación, y se explica cualquier diferencia, porque no tienen por qué
  coincidir en todo momento: `summarize()` sirve la instantánea del último
  `runAll()` exitoso y la simulación usa los aptos vivos al ejecutarse. Si
  difiere, se anota en qué momento se leyó cada cifra, se registra la cifra
  real de cada lectura y la discrepancia; ningún conteo de este
  procedimiento codifica 372 como constante.
- Cada fila persistida trae `prequal_evaluation_id` y `prequal_config_sha256`
  (64 hex, etapa 1) y su fila normalizada alineada con la población por
  `identity + observed_at + digest`. Una fila desalineada cuenta como
  anomalía en el resumen de corrida (`anomalies`, §2.2): con anomalías > 0 la
  lectura económica se detiene hasta explicarlas.
- Etapa 2 nunca resucita excluidos: la capa Pareto se calcula **solo sobre
  aptos**, pero los índices BOS (O/C/R) se calculan sobre **toda la población
  vigente del catálogo** (última observación por identidad) y de ese cálculo
  solo se retienen las filas apto. Un producto no `apto` no se persiste ni
  entra en la cola; únicamente forma parte de la base de cálculo BOS de la
  población completa.

### 1.2 Etapa 2 ya evaluada y persistida

- La tabla `bakata_stage2_result_v1` contiene, por identidad, una sola fila:
  índices BOS `(O, C, R)`, gates, `pareto_layer / pareto_stratum /
  pareto_track`, rentabilidad por escenario, `evaluated_at` y el registro
  completo en `record_payload` (incluye la fila BOS y su manifiesto).
- Las lecturas (`summarize()`, `listQueue()`, `getResult()`) sirven la
  **instantánea (snapshot) del último `runAll()` exitoso**. Entre corridas, un
  producto degradado fuera de `apto` sigue apareciendo hasta que la siguiente
  corrida exitosa lo pode. Por eso toda cifra citada debe ir acompañada de
  `population_sha256`, `stage2_config_sha256` y `evaluated_at`
  (§4, §8): sin esa tripleta, el número no es atribuible a ninguna población.
  Ojo: `runAll()` **no es atómico ante un fallo** — hace upsert de los bloques
  cambiados antes de podar y de avanzar el checkpoint, así que una corrida
  interrumpida puede dejar filas ya actualizadas conviviendo con las
  anteriores, y las lecturas no distinguen una corrida fallida de una
  exitosa.
- El checkpoint (opción `bakata_stage2_checkpoint_v1`) es **solo un registro
  de finalización** `{done, population_sha256, config_sha256,
  prequal_rules_version, evaluated_at}`: **no** es una puerta de salto. Cada
  `runAll()` recalcula la pasada completa y omite solo las filas sin cambios
  (comparación que incluye los índices BOS, sensibles al reloj de
  evaluación). Una corrida interrumpida deja el checkpoint intacto y no poda
  nada; reejecutar es seguro e idempotente.
- Tamaños de capa: `countsByLayer()` cuenta solo capas no nulas y
  `layers` de `summarize()` solo capas ≥ 1. La suma de capas puede ser
  menor que `total_aptos_evaluated` si hay filas sin capa (`pareto_layer`
  nulo, no rankeables): esa diferencia se reporta, no se rellena. El tamaño
  de la capa 1 es siempre el `countsByLayer["1"]` vigente (misma regla que
  `N1` en el plan de etapa 3), nunca una constante de contexto.

### 1.3 Configuración de costes cargada (provisional o no)

- La configuración vigente que lee el motor es
  `loadConfig() ?? defaultConfig()` (opción `bakata_stage2_config_v1`,
  validación fail-closed de claves exactas en cada nivel). Si no hay
  configuración válida, el motor usa el esqueleto por defecto: costes `null`,
  modo de adquisición `unknown`, `provisional = true`. **Ese esqueleto no
  computa economía**: su salida correcta es diagnóstico de faltantes, no
  ceros vendibles (§3.3).
- Una configuración cargada puede ser **provisional** (`provisional = true`
  dentro de la parte de rentabilidad) o firme (`false`). Provisional no
  bloquea la lectura; obliga a etiquetar toda conclusión como provisional y a
  registrar el SHA (§8). Nunca se «promueve» ocultando el flag.
- Se registra además el estado de procedencia de costes declarados por el
  formulario estructurado (`costProvenanceStatus()`:
  `absent | current | stale`, ligado al SHA de la configuración de
  rentabilidad; se conserva aunque quede obsoleto y nunca altera el hash del
  motor). `stale` significa «la configuración cambió por otra vía»: las
  cifras describen la configuración vigente, no la procedencia anterior.
- Identidad de la configuración: la versión de rentabilidad cumple
  `profitability-\d+\.\d+\.\d+` (`config_version` en cada salida por
  escenario) y su huella es `CommercialProfitability::configSha256()`; la
  configuración completa de etapa 2 se huella como `stage2_config_sha256` y
  cubre además los umbrales BOS. Ambas huellas van a la evidencia (§8).

### 1.4 Evidencia de aptos disponible para leer

Por identidad debe poder leerse el registro completo persistido:
`indexes {O, C, R}`, `gates`, `pareto {layer, stratum, track}`,
`profitability {conservative, base, favorable}`, `bos` y `bos_manifest`,
más `population_sha256`, `stage2_config_sha256`, `bos_version`,
`prequal_rules_version` y `evaluated_at`. Si una lectura devuelve solo la
fila de tabla sin `record_payload` decodificable, el detalle económico se
consulta con `getResult(identity)` (§2.1), que devuelve el registro completo.

---

## 2. Cómo ejecutar

Hay exactamente dos modos de obtener la lectura económica, más la vía sin
WP-CLI. Los tres comandos exigen usuario con `manage_options`; en WP-CLI el
límite de capacidad es el usuario de contexto (`--user=<administrador>`).

### 2.1 Lectura de la tabla etapa 2 existente (no recalcula)

Sin escribir nada, la instantánea vigente se lee con las operaciones del
store (superficie de administración / código):

| Operación | Qué devuelve | Uso en esta evaluación |
|---|---|---|
| `summarize()` | `total_aptos_evaluated`, `layers`, `gates {G1_fail, G2_fail, not_configured}`, `index_availability {O, C, R}`, `profitability_availability {computed, insufficient_cost_data}` | Verificar población y disponibilidad antes de interpretar (§1). Ojo: «computed» del resumen cuenta el escenario **base**; el detalle por producto (§3) manda para conservador y favorable. |
| `listQueue(capa?, categoryKey?, proveedor?, cursor?, límite 1–500)` | Página en orden de cola: capa ↑, `O` ↓, `C` ↓, `R` ↑ (nulos al final en cada clave numérica), `store` ↑, `external_id` ↑, `identity` ↑. El segundo parámetro es `categoryKey` (SHA-256 de las categorías normalizadas), no una etiqueta; el límite se recorta con `max(1, min(500, límite))`, no se rechaza | Orden de revisión (§4). Es orden de trabajo, no veredicto económico. |
| `getResult(identity)` | Registro completo de una identidad (identity de 64 hex; otra forma se rechaza) | Detalle por producto: componentes, `missing_codes`, flags y triple de escenarios (§3). |

Esta lectura es la **línea base**: se captura (con sus SHA) antes de cualquier
corrida con escritura, porque una escritura exitosa reemplaza la instantánea
(actualiza filas cambiadas y poda las que ya no son aptas).

### 2.2 Simulación sin escritura: `wp bakata-stage2 eval --simulate`

```text
wp bakata-stage2 eval --simulate --user=<usuario_administrador>
```

- Calcula en memoria la misma pasada completa (BOS sobre **toda** la población
  vigente —última observación por identidad— reteniendo solo las filas apto,
  Pareto solo sobre aptos, rentabilidad por escenario) con
  la configuración **almacenada** — o el esqueleto por defecto si no hay
  configuración válida — y **no escribe** filas ni checkpoint. No instala la
  tabla. No acepta argumentos posicionales ni valores en flags: cualquier
  flag desconocido aborta con error.
- Imprime una sola línea JSON con el resumen `simulateCandidate()` y el
  mensaje `Commercial stage-2 simulation completed; no rows were written.`
  Campos: `valid`, `stage2_config_sha256`, `bos_version`, `population`,
  `population_sha256`, `apto_count`, `anomalies`, `counts_by_gate`,
  `counts_by_layer`, `queue_identities`, `index_availability`,
  `profitability_availability {computed, insufficient_cost_data}`,
  `evaluated_at`.
- Lectura correcta de la simulación: `valid = false` significa
  **configuración candidata inválida** (conteos en cero por construcción);
  no significa catálogo vacío. `insufficient_cost_data` alto significa
  «faltan costes declarados», nunca «productos sin valor».
- Esta es la vía para probar una configuración candidata **después** de
  cargarla por la vía autorizada de guardado (formulario estructurado o JSON
  avanzado): el CLI evalúa la configuración almacenada vigente; no recibe un
  archivo de configuración por flag. Para variantes en memoria sin guardar,
  el punto de entrada es el método `simulateCandidate(config, asOf)` a nivel
  de código (§6).

### 2.3 Corrida con escritura: `wp bakata-stage2 eval` (solo en ventana autorizada)

```text
wp bakata-stage2 eval --user=<usuario_administrador>
```

- Instala la tabla si falta y ejecuta `runAll()` hasta completar: pasada
  completa, upsert **solo de filas cambiadas** (en bloques), poda de filas
  fuera del conjunto apto validado de esta corrida y, solo tras el éxito
  total, avance del checkpoint. Imprime una sola línea JSON con las claves
  reales de `runAll()`: `scanned`, `changed`, `skipped`, `anomalies`,
  `done`, `evaluated_at`, `population`, `population_sha256`,
  `stage2_config_sha256`, `bos_version`, `counts_by_gate`,
  `counts_by_layer`, más el mensaje
  `Commercial stage-2 evaluation completed.` No incluye `valid`,
  `apto_count`, `queue_identities`, `index_availability` ni
  `profitability_availability`: esas claves son de `simulateCandidate()`
  (§2.2).
- **Solo en ventana autorizada**: la escritura reemplaza la instantánea que
  leen §2.1 y las decisiones anteriores. Antes de lanzarla se captura la
  línea base (§2.1); después se relee y se compara población/SHA (§8). Si
  cambió la población, es una instantánea nueva: las decisiones de la
  anterior no se transfieren.
- Fallos: el error impreso está saneado (clase + mensaje truncado a 300
  caracteres, sin caracteres de control). Ante un fallo se conservan stdout
  y stderr como evidencia y se diagnostica; no se reintenta a ciegas
  (§8).

### 2.4 Memoria para corridas largas: 512M

La pasada completa (BOS sobre ~10⁴ observaciones) supera un límite de 128M
con holgura; el runner en repo deja constancia de un pico medido de 152 MB
en el puesto de pruebas. Para cualquier corrida larga (simulación o
escritura sobre la población completa), lanzar el CLI con
`memory_limit = 512M`, por ejemplo anteponiendo
`php -d memory_limit=512M` a la invocación de WP-CLI disponible en el
entorno. Un `Allowed memory size exhausted` a mitad de pasada no es un
resultado económico: es una corrida fallida que se registra y se repite con
el límite correcto dentro de la misma ventana autorizada.

### 2.5 Alternativa cuando la imagen no trae WP-CLI: `scripts/run-bakata-stage2-eval.php`

La imagen productiva verificada no lleva binario `wp`; el runner del repo
reproduce el arranque probado (carga WordPress como `www-data`, actúa como
usuario 1 administrador, `install()` + `runAll()` sobre observaciones y
resultados **almacenados**, cero consultas a proveedores):

```text
docker cp scripts/run-bakata-stage2-eval.php <WP_CONTAINER>:/tmp/run-bakata-stage2-eval.php
docker exec --user 33:33 <WP_CONTAINER> php -d display_errors=0 /tmp/run-bakata-stage2-eval.php > stage2-eval-out.json
```

- El propio script fija `ini_set('memory_limit', '512M')` (§2.4 cumplido por
  construcción) y exige `manage_options` sobre el usuario impuesto.
- Salida: un único objeto JSON con `summary` (el de `runAll()`),
  `counts_by_layer`, `gates` (de `summarize()`) y `wall_seconds`.
- **Advertencia**: este runner **siempre escribe** (es la vía de corrida
  completa). No tiene modo simulación. Trátelo con la misma ventana
  autorizada que §2.3, y capture la línea base de §2.1 antes de lanzarlo.

---

## 3. Métricas por producto y su lectura exacta

Cada producto produce **tres salidas independientes**, una por escenario:
`conservative`, `base`, `favorable` — siempre lado a lado, **nunca
promediadas**: no existe score mezclado y ningún escenario sustituye a los
otros. Lo que sigue se aplica escenario por escenario; cuando una afirmación
de decisión usa varios escenarios, los cita todos (§5).

### 3.1 Fórmulas del motor (metodología §3, implementación exacta)

Con `P = display_price` (monto pagado en puerta; ya incluye el incremento
del plan, que nunca se cuenta dos veces), `r = refusal_bps` y
`q = return_bps` del escenario, y costes declarados en la configuración:

```text
C_acq            = unidad + bpsAmount(unidad, platform_fee_pct_bps) + platform_fee_fixed_cop
                   (solo si TODO lo de §3.2-adquisición está declarado; si no, null)
cod_fee_cop      = cod_fixed_cop + bpsAmount(P, cod_pct_bps) + insurance_cop
collection_fee_expected_cop
                 = bpsAmount(gateway_tariff, prepaid_mix_bps)
                 + bpsAmount(cod_fee_cop, 10000 - prepaid_mix_bps)
CM_kept          = P - C_acq - F_out - collection_expected
                 - K_pack - CAC_d - K_handle
Loss_RTO         = F_out + F_ret + K_pack + CAC_d + K_handle
Loss_postdel     = P - recovery_value + F_ret + K_handle
A                = roundHalfUp((10000-q)*CM_kept - q*Loss_postdel) / 10000   (paso 1)
E[CM_ship]       = roundHalfUp((10000-r)*A - r*Loss_RTO) / 10000             (paso 2)
CAC_max          = E0 / ((1-r)(1-q) + r),  con E0 = E[CM_ship] a CAC_d = 0
r* (primario)    = A / (A + Loss_RTO)         [en bps; resuelve E(r) = 0 con q]
CAC por conservado = CAC_d / ((1-r)(1-q))
```

Notas de implementación que cambian la lectura:

- `CM_kept` resta `collection_fee_expected_cop` — la mezcla ponderada entre
  pasarela y recaudo COD — y **nunca ambas tarifas completas**. En COD puro
  (`prepaid_mix_bps = 0`, o mezcla nula sin pasarela declarada) el componente
  de pasarela vale 0 con flag `gateway_zero_cod_only` y el recaudo esperado
  es la tarifa COD completa.
- `CAC_max` **no** es `E[CM_ship]` a `CAC = 0`: como el CAC también vive
  dentro de `Loss_RTO`, el máximo que lleva `E` a cero despeja el coeficiente
  `[(1-r)(1-q) + r]` (computado exacto como
  `((10000-r)(10000-q) + r*10000) / 10^8`). El `E` a CAC cero viaja como
  componente `expected_cm_at_zero_cac_cop` (numerador `E0`).
- `r*` primario resuelve `E(r) = 0` completo a través de `A`. El valor
  simplificado `CM_kept / (CM_kept + Loss_RTO)` (caso `q = 0` de la
  metodología) se conserva solo como componente diagnóstico
  `r_star_simplified_bps`: no es el `r_star_bps` que se decide con él cuando
  `q > 0`.

### 3.2 Componentes declarados (qué entra y qué nunca entra)

| Bloque | Componentes de la salida | Regla fail-closed |
|---|---|---|
| Precio y adquisición | `display_price_cop`, `acquisition_unit_cop`, `platform_fee_cop`, `acquisition_cop` | `suggested_price` se acepta en la fila de etapa 1 pero **el motor nunca lo lee**: la diferencia sugerido − mostrado es posicionamiento, no margen. `C_acq` solo existe si (1) `acquisition.mode = sale_price_payable`, (2) hay coste unitario declarado — el campo de fila `declared_acquisition_cop` si la clave está presente (un `null` explícito anula el mapa), si no el mapa `acquisition_unit_costs_cop` por `identity` y luego por `external_id` — y (3) ambas tarifas de plataforma están declaradas (un cero genuino se declara `0`, nunca se infiere). Cualquier hueco ⇒ `acquisition_cop = null`. |
| Logística | `outbound_cop`, `return_freight_cop`, `insurance_cop`, `cod_fee_cop` | El bundle `logistics.default` se **reemplaza entero** por el override exacto `logistics.by_warehouse[warehouse]` cuando la etiqueta coincide: los `null` del override quedan faltantes, jamás se rellenan campo a campo desde el default. Claves del bundle: `outbound_cop`, `return_freight_cop`, `cod_fixed_cop`, `cod_pct_bps`, `insurance_cop`. |
| Cobro esperado | `gateway_tariff_cop`, `gateway_fee_cop`, `cod_fee_expected_cop`, `collection_fee_expected_cop` | Mezcla según §3.1. Con mezcla > 0 falta tarifa de pasarela ⇒ `gateway_fee_unknown`; mezcla nula con pasarela declarada ⇒ `prepaid_mix_unknown`. |
| Manejo y escenario | `packaging_cop`, `handling_cop`, `recovery_value_cop`, `refund_cop` (= `P`) | Tasas por escenario: `refusal_bps`, `return_bps`, `cac_cop_per_dispatched`, `recovery_pct_bps`. Sin tasa declarada, el escenario no computa (§3.3) aunque los costes existan. |

> Nunca se fabrica un coste. Ausencia declarada ⇒ componente `null`, código
> en `missing_codes` y salidas principales nulas (§3.3). La ausencia jamás
> se lee como cero — salvo el cero explícitamente declarado, que sí es un
> dato.

### 3.3 Estado, faltantes y banderas

Salida por escenario (forma exacta del motor):

```text
identity, scenario,
status: computed | insufficient_cost_data,
components: {...todos los de §3.2 más CM_kept_cop, Loss_RTO_cop, Loss_postdel_cop,
             expected_cm_ship_cop, expected_cm_at_zero_cac_cop,
             cac_per_kept_cop, r_star_simplified_bps...} (cada uno ?int),
missing_codes, flags,
E_CM_ship_cop, CAC_max_cop, r_star_bps, cac_per_kept_cop,
config_version, evaluated_at
```

- `E_CM_ship_cop`, `CAC_max_cop` y `r_star_bps` de nivel superior son
  **no nulos solo cuando `status = computed`** (es decir, `missing_codes`
  vacío). Los componentes individuales muestran honestamente lo computable
  con lo declarado (p. ej. `Loss_RTO_cop` no depende del coste de
  adquisición): un componente con valor en una fila `insufficient` **no**
  convierte esa fila en computada.
- `cac_per_kept_cop` es excepción parcial: depende solo de las tasas del
  escenario, así que puede ser entero en una fila insuficiente por otros
  costes. Se lee como «CAC efectivo bajo esas tasas», no como fila computada.
- Configuración inválida ⇒ fallo cerrado por escenario con
  `missing_codes = [config_invalid]` y todo nulo; jamás hay respaldo a
  valores por defecto porque el motor no inventa tarifas por defecto.

`missing_codes` (orden determinista; vacío ⇔ `computed`). La acción de
cierre es siempre declarar el dato en la configuración/fila, nunca imputarlo:

| Código | Significado | Cierre típico |
|---|---|---|
| `config_invalid` | Configuración no válida (validación fail-closed) | Corregir y versionar la configuración; no hay lectura económica |
| `scenario_unknown` | Escenario fuera de `conservative/base/favorable` (solo vía código) | No aplica al lote normal de tres escenarios |
| `display_price_missing_or_invalid` | `P` ausente, no positivo o fuera de rango | Revisar la observación de etapa 1; no computar |
| `declared_acquisition_invalid` | Coste unitario presente pero malformado o fuera de rango | Corregir la declaración unitaria de esa identidad |
| `acquisition_cost_unknown` | Modo ≠ `sale_price_payable` o unidad ausente (ni fila ni mapa) | Declarar modo y unidad por `identity`/`external_id` |
| `platform_fee_unknown` | Con modo pagadero, falta `%` o falta fijo de plataforma | Declarar ambos (el `0` genuino se escribe `0`) |
| `logistics_outbound_unknown` | `F_out` nulo en el bundle aplicable | Declarar salida en default o en el override del warehouse |
| `logistics_return_freight_unknown` | `F_ret` nulo en el bundle aplicable | Declarar retorno en el bundle aplicable |
| `logistics_cod_unknown` | Alguno de `cod_fixed_cop`, `cod_pct_bps`, `insurance_cop` nulo | Completar la tarifa COD del bundle aplicable |
| `prepaid_mix_unknown` | Mezcla prepago nula con pasarela declarada | Declarar la mezcla o retirar la pasarela |
| `gateway_fee_unknown` | Mezcla > 0 sin tarifa de pasarela completa | Declarar `%` y fijo de pasarela |
| `handling_unknown` | `packaging_cop` o `handling_cop` nulos | Declarar ambos conceptos de manejo |
| `scenario_refusal_unknown` | `refusal_bps` del escenario sin declarar | Declarar `r` del escenario (§6) |
| `scenario_return_unknown` | `return_bps` del escenario sin declarar | Declarar `q` del escenario |
| `scenario_cac_unknown` | `cac_cop_per_dispatched` del escenario sin declarar | Declarar `CAC_d` del escenario (§6) |
| `recovery_pct_unknown` | `recovery_pct_bps` del escenario sin declarar | Declarar recuperación del escenario |

`flags` (informativos; no sustituyen a `missing_codes`):

| Bandera | Significado exacto |
|---|---|
| `gateway_zero_cod_only` | COD puro: pasarela esperada 0 y recaudo esperado = tarifa COD completa |
| `cac_max_nonpositive` | `CAC_max ≤ 0`: incluso con CAC 0 el escenario pierde |
| `r_star_negative_no_feasible_rate` | `r_star < 0`: no existe tasa de rechazo factible que equilibre |
| `r_star_undefined_nonpositive_denominator` | `A + Loss_RTO ≤ 0`: `r*` indefinido (ojo: puede haber `r_star_simplified` diagnóstico; no se decide con él) |
| `cac_max_undefined_zero_coefficient` | Coeficiente `[(1-r)(1-q)+r] = 0`: `CAC_max` indefinido |
| `cac_per_kept_undefined_zero_delivery_probability` | `(1-r)(1-q) = 0`: CAC por conservado indefinido |

### 3.4 Lectura exacta de las cuatro métricas de decisión

Las cuatro se leen **por escenario**, con las tasas de ese escenario. Tabla
de lectura obligatoria (toda cita en §5/§8 usa esta semántica):

| Métrica (clave) | Qué es, exactamente | Cómo se lee | Errores prohibidos |
|---|---|---|---|
| **`CM_kept_cop`** — margen por pedido conservado | Contribución de un pedido **entregado y no devuelto tras la entrega**, ya restando el `CAC_d` del escenario y el cobro esperado ponderado: `P − C_acq − F_out − collection_expected − K_pack − CAC_d − K_handle`. Es la pieza `CM_kept` de `A`, no un resultado por despacho. | Positivo y grande = cada conservado subsidia rechazos y devoluciones. Su signo manda sobre el de `E` junto a las pérdidas (si `CM_kept ≤ 0` con pérdidas ≥ 0, `E ≤ 0`). Se cita con sus componentes (§3.2) y el `CAC_d` del escenario. | No es «el margen del producto»: omite `r` y `q` completos. No se promedia entre escenarios. |
| **`E_CM_ship_cop`** — valor esperado por despacho | Esperanza de contribución **por pedido despachado** bajo las tasas declaradas: `(1−r)·A − r·Loss_RTO` con `A = (1−q)·CM_kept − q·Loss_postdel` (doble redondeo, §3.1). Componente espejo: `expected_cm_ship_cop`. | `> 0`: bajo esos supuestos declarados, el despacho esperado no destruye valor. `≤ 0`: lo destruye. **Es un escenario calculado, no una medición** (§7). Siempre va acompañado de `r`, `q`, `CAC_d` y `recovery` del escenario y de los SHA. | Nunca un solo número como verdad; nunca el favorable como titular; nunca promediado con otros escenarios. |
| **`CAC_max_cop`** — gasto publicitario máximo por despacho | CAC por despacho que lleva `E` a cero con `r/q` del escenario: `E0 / [(1-r)(1-q)+r]`. Mismo denominador por despacho que el `CAC_d` declarado. | Se decide comparándolo con el `cac_cop_per_dispatched` **del mismo escenario** (§4): `CAC_d ≤ CAC_max` deja `E ≥ 0` en el modelo sin redondear, pero esa garantía es **aproximada en el borde por redondeo, no exacta**, porque `CAC_max`, `A` y `E` se redondean por separado. Negativo (o flag `cac_max_nonpositive`) = ni regalando la publicidad el escenario equilibra. Numerador: `expected_cm_at_zero_cac_cop`; denominador: el coeficiente (§4.3). | No es el `E` a CAC cero (ese es `E0`, el numerador). No se compara contra otro escenario ni contra CAC por conservado. |
| **`r_star_bps`** — tasa de rechazo de equilibrio | Rechazo por despacho que lleva `E` a cero en el modelo completo: `A / (A + Loss_RTO)`, en bps. `r_star_simplified_bps` = `CM_kept/(CM_kept+Loss_RTO)` es diagnóstico del caso `q=0`. | Se decide comparándolo con el `refusal_bps` **del mismo escenario**, en bps contra bps (§4): `r < r_star` equilibra por el lado del rechazo. Negativo = sin tasa factible (flag). Numerador: `A`; denominador: `A + Loss_RTO`. | No usar la versión simplificada como primaria si `q > 0`. No comparar contra `q` (devolución post-entrega): son tasas distintas con denominadores distintos. |
| **`missing_codes`** | Lista determinista de datos declarados que faltan o son inválidos **en ese escenario** (costes compartidos + tasas propias). Vacía ⇔ `computed`. | Es un parte de trabajo: cada código se traduce a su declaración de cierre (§3.3) y la fila queda **pendiente de datos** (§5), con sus componentes parciales visibles como diagnóstico. Puede diferir entre escenarios de un mismo producto (tasas por escenario). | Nunca tratar `null` como 0, nunca ordenar una fila insuficiente como si fuera la última económica, nunca «completar» un coste a ojo. |

Lectura conjunta mínima por producto (plantilla de cita en §5): triple
`(E_CM_ship_cop, CAC_max_cop, r_star_bps)` de los tres escenarios, `status`
de cada escenario, `missing_codes` si alguno, banderas si alguna, y la
tupla de supuestos `(r, q, CAC_d, recovery)` de cada escenario. Sin esa
plantilla, ninguna conclusión económica de esta evaluación es válida.

---

## 4. Comparación de candidatos

### 4.1 Orden de revisión: Pareto/BOS proponen, la economía dispone

1. **Orden de trabajo (sin valor económico intrínseco):** la cola persistida
   de etapa 2 — capa Pareto ↑, luego `O` ↓, `C` ↓, `R` ↑ (nulos al final),
   `store` ↑, `external_id` ↑, `identity` ↑ — es el orden en que se revisa.
   La capa gobierna el esfuerzo de revisión; **no** certifica rentabilidad y
   **nunca** descarta por sí sola: los dominados viven en capas posteriores.
2. **Filtros económicos explicables (dentro de cada escenario, §3.4):**
   signo de `E_CM_ship_cop`; holgura de publicidad
   `CAC_max_cop − cac_cop_per_dispatched ≥ 0`; holgura de rechazo
   `r_star_bps − refusal_bps ≥ 0` (riesgo de rechazo contra su equilibrio);
   punto de equilibrio publicitario = la primera holgura (mismo denominador
   por despacho). Cada filtro se muestra con sus dos números; no se combinan
   en un score.
3. **Desempate:** si dos productos empatan en los filtros citados, manda el
   orden de cola (reproducible) y la decisión lo deja escrito. Saltarse la
   cola por un filtro económico es válido solo registrándolo (§8) con la
   triple de ambos productos.

### 4.2 Reglas para no comparar filas no computadas

- Solo se comparan económicamente filas con `status = computed` **en el
  mismo escenario y con la misma `population_sha256` y el mismo
  `stage2_config_sha256`** (y, por tanto, la misma `config_version` de
  rentabilidad). Mezclar instantáneas o configuraciones es comparar
  supuestos distintos, no productos.
- Una fila `insufficient_cost_data` **no entra en el ranking económico**:
  se lista aparte con sus `missing_codes` por escenario (§5, pendiente de
  datos). Ordenarla «al final con cero» fabricaría un veredicto.
- Los conteos de disponibilidad se citan como fracción con denominador:
  `computed / total_aptos_evaluated` (y, en simulación, sobre `apto_count`).
  El `computed` de `summarize()` es el del escenario base: para afirmar
  disponibilidad conservadora/favorable se cuentan los `status` por
  escenario del detalle, no se extrapola el titular.
- Comparaciones entre warehouses: `warehouse` **no se persiste en etapa 2**;
  se obtiene de etapa 1/catálogo por `identity` al citar el producto. El
  bundle aplicable (default u override) forma parte del número. Se muestra
  siempre ese `warehouse` (desde etapa 1) y qué bundle aplicó; una
  diferencia económica entre dos productos de distinto bundle puede ser una
  diferencia de tarifa declarada, y se dice así.

### 4.3 Mostrar siempre numerador y denominador

Ninguna métrica de §3.4 se cita desnuda. Formato de cita obligatorio:

| Cita | Numerador | Denominador | Presentación |
|---|---|---|---|
| `E_CM_ship_cop` | `(10000−r)·A − r·Loss_RTO` (con `A` ya redondeado) | `10000` (por despacho; `r`, `q` en bps) | `E = … COP/despacho` + tupla `(r, q, CAC_d, recovery)` del escenario |
| `CAC_max_cop` | `E0 = expected_cm_at_zero_cac_cop` | `[(10000−r)(10000−q) + r·10000] / 10^8` | `CAC_max = E0 / coef = … COP` + `CAC_d` del escenario al lado; `A`, `E0`/`E` y `CAC_max` se redondean por separado, así que `CAC_d ≤ CAC_max ⇒ E ≥ 0` es aproximada en el borde por redondeo, no exacta |
| `r_star_bps` | `A` (valor por entregado) | `A + Loss_RTO` | `r* = A/(A+Loss_RTO)·10000 = … bps (… %)` + `refusal_bps` del escenario |
| `cac_per_kept_cop` | `CAC_d` | `(1−r)(1−q)` | `CAC/conservado = CAC_d / ((1−r)(1−q)) = …` |
| Disponibilidad y conteos | Casos (`computed`, por capa, por decisión) | `total_aptos_evaluated` (o `apto_count`) | Siempre `n / N` con la población y su SHA |

Ejemplo de forma (con marcadores, sin valores de catálogo):
`base: E_CM_ship_cop = ⌊((10000−r)·A − r·Loss_RTO)/10000⌉ = <E> COP/despacho`
(reproduce el motor solo con su regla de redondeo; §3.1).

---

## 5. Reglas de decisión

Categorías de **esta** evaluación, siempre bajo una misma
`(population_sha256, stage2_config_sha256)` y con la plantilla completa de
§3.4. «Pasa a revisión económica» significa únicamente que un humano revisa
el caso con la evidencia delante; **no** autoriza publicación, gasto ni
envío (`commercial_authorized` sigue `false`).

| Categoría | Condición (todo en la misma instantánea/configuración) | Acción |
|---|---|---|
| **A. Pasa a revisión económica (prioritaria)** | `computed` en los tres escenarios; `E_CM_ship_cop > 0` en **conservador y base** (el favorable se muestra igualmente); `CAC_max ≥ CAC_d` en conservador y base; `r_star_bps ≥ refusal_bps` en conservador y base; sin banderas `cac_max_nonpositive` ni `r_star_negative_no_feasible_rate` en esos escenarios | Revisión humana con la triple y la sensibilidad de §6 delante. Se programa por orden de cola (§4.1) salvo salto registrado. |
| **B. Borde / sensible — revisión reforzada** | `computed` en los tres, pero alguna condición de A cambia de signo entre escenarios (p. ej. favorable positivo y conservador `≤ 0`), o alguna holgura queda en cero, o aparece bandera de equilibrio indefinido/negativo en algún escenario | No prioritaria automática. Pasa por §6 (sensibilidad) antes de decidir; con frecuencia queda en revisión humana individual, no en lote. |
| **C. Pendiente de datos** | Cualquier escenario necesario en `insufficient_cost_data` (como mínimo base), o `missing_codes` no vacío en la plantilla | **Nunca** descarte ni último puesto económico. Se asigna cierre por código (§3.3): quién declara qué dato y en qué población/configuración se reevaluará. Los componentes parciales se usan solo para diagnosticar qué falta. |
| **D. Descarte económico de esta evaluación** | `computed` en los tres escenarios **y** `E_CM_ship_cop ≤ 0` en **los tres** (con sus `CAC_max ≤ 0` / banderas asociadas mostrados) | Se excluye de la revisión económica de esta corrida con motivo escrito y reversible: una nueva configuración declarada (nuevo SHA) o una nueva población reabren el caso. Jamás blacklist permanente ni «descartado definitivo». |

Reglas que atraviesan la tabla:

- **Nunca un solo margen como verdad.** Toda decisión cita la triple de
  escenarios con supuestos y SHA (§3.4, §4.3). Una decisión que solo puede
  sostenerse con el escenario favorable se clasifica como mucho «B».
- **Pendiente ≠ descartado, y viceversa.** Una fila C con `CM_kept_cop`
  parcial positivo no «casi pasa»: sin `computed` no hay economía que
  comparar. Una fila D no se rescata con componentes parciales de otra
  configuración.
- **Las puertas BOS no son economía.** `G1_fail/G2_fail` o `not_configured`
  (umbrales BOS sin declarar) ordenan la revisión de evidencia, pero no
  crean ni destruyen valor: un producto con gates en fallo puede estar en
  A… si su economía computa; la revisión lo tendrá en cuenta como riesgo de
  evidencia, registrado aparte, nunca fusionado en un score.
- Toda migración de categoría entre corridas se explica por el cambio que
  la causó (nueva población, nuevo SHA de costes, nueva tasa de escenario):
  si no hay explicación, la corrida anterior se conserva como evidencia y
  la nueva no se usa para decidir hasta diagnosticarla (§8).

---

## 6. Sensibilidad obligatoria

La metodología §3 pone la sensibilidad por delante del margen puntual y §8
exige reportar qué parámetros voltean el conjunto elegible. En esta
evaluación son **obligatorios** cuatro parámetros: `r` (rechazo), `CAC`,
zona de envío y mapeo de `C_acq`. Para cada uno se declara el cambio de
prueba, se reejecuta sin tocar lo demás (misma población, mismo resto de la
configuración) y se reportan: disponibilidad (`computed/insufficient`),
cambios de signo de la triple, migraciones de categoría (§5) y diferencias
de `missing_codes`. Esas son las «listas de volteo» de §8: una lista grande
de volteos marca umbral frágil ⇒ el producto va a banda de revisión humana
(B), no se afina el parámetro hasta que «salga».

Vías de ejecución de variantes, sin inventar flags: (a) simulación de la
configuración **almacenada** (§2.2) tras cargarla por la vía autorizada;
(b) `simulateCandidate(config candidata, asOf)` a nivel de código, que
calcula en memoria sin escribir (config inválida ⇒ `valid = false` con
conteos en cero: no es una variante válida); (c) para `r`, el barrido
`sweepRefusal(...)` del motor a nivel de código, que devuelve por punto de
rejilla (bps únicos ascendentes `0..10000`) el `E_CM_ship_cop` y el tipo de
equilibrio (`exact | interpolated | above_grid | below_grid |
insufficient_cost_data | no_crossing`) — no hay CLI de barrido en el repo y
este procedimiento no inventa uno. Una variante que nunca se ejecutó se
declara «no probada» en la evidencia; no se sustituye por intuición.

| Parámetro | Dónde vive | Por qué domina (metodología §3.3) | Prueba obligatoria en esta evaluación | Señal de fragilidad |
|---|---|---|---|---|
| **`r` — rechazo por despacho** (`refusal_bps`) | Tasas por escenario en la configuración de rentabilidad | **Domina.** Cada punto de `r` destruye un margen conservado **y** suma pérdida RTO completa (fletes de ida y vuelta + embalaje, manejo y CAC hundidos). Es el término que más modelos ingenuos omiten y el corregido en §3.1. | Reportar la triple con su `r` por escenario; para productos B/D, barrido de `r` a nivel de código (§6) y comparación `r` vs `r_star_bps` por escenario. Variantes de escenario ya separan conservador/base/favorable: leer el signo en los tres antes que cualquier media. | Signo de `E` que voltea dentro del rango de escenarios, o `r` a 0–1 puntos de `r_star`: B obligatoria. |
| **`CAC` — publicidad por despacho** (`cac_cop_per_dispatched`) | Tasas por escenario; su presión por conservado es `CAC_d / [(1−r)(1−q)]` | **Segundo.** El CAC se amplifica al dividir por la probabilidad de conservar y además vive dentro de `Loss_RTO`: sube la pérdida de cada rechazo. Su techo útil es `CAC_max` (§3.4), no una cifra de campaña. | Para cada escenario, holgura `CAC_max − CAC_d` impresa (§4.3). En variantes, mover solo `CAC_d` y contar volteos de signo y de categoría. Nunca afirmar un CAC «de mercado» desde esta evaluación: no hay ventas (§7). | `CAC_max` cerca de `CAC_d` del escenario base en A, o negativo en conservador: B con sensibilidad `r×CAC` antes de priorizar. |
| **Zona de envío** (bundle logístico) | `logistics.default` frente a override exacto `logistics.by_warehouse[warehouse]` (reemplazo wholesale, §3.2) | Los fletes son costes **fijos por despacho** frente al ticket: en tickets bajos pesan estructuralmente más, y el override cambia el bundle entero de golpe (incluido recaudo+seguro). La dispersión por ruta declarada en la literatura citada (§3.2 de la metodología) es contexto, **no** tarifa Bakatá. | Citar por producto `warehouse` + bundle aplicado. Comparar A/B entre warehouses solo mostrando esa diferencia. Variante obligatoria: recalcular productos sensibles con el bundle de su warehouse frente al default (en simulación/código) y reportar volteos. Un `null` dentro del override es faltante, no «hereda del default». | Productos cuyo signo depende del warehouse declarado, o blocks enteros `insufficient` por un campo del override: pendiente de datos por código logístico, no descarte. |
| **Mapeo de `C_acq`** (modo + unidad + tarifa de plataforma) | `acquisition.mode`, mapa `acquisition_unit_costs_cop` (precedencia fila > mapa por `identity` > `external_id`), `platform_fee_pct_bps` + `platform_fee_fixed_cop` | Desplaza `CM_kept` **COP a COP** (y en `E`, multiplicado por `(1−r)(1−q)`): un error de mapeo voltea los tres escenarios en la misma dirección a la vez. Además todo el bloque es fail-closed (§3.2): sin mapeo completo no hay economía. `suggested_price − display_price` **no** es sustituto (§3.2). | Verificar por producto los tres requisitos de §3.2 y la fuente de la unidad usada. Variante obligatoria ante duda de mapeo: corregir la declaración (nuevo SHA) y reejecutar en simulación, reportando filas que cambian de `insufficient` y volteos de signo. Nunca «estimar» la unidad desde el precio mostrado. | Bloques enteros pendientes por `acquisition_cost_unknown`/`platform_fee_unknown`, o A que colapsan al corregir una unidad: el mapeo manda sobre cualquier orden de cola. |

Compañeros inseparables (se reportan siempre junto a `r`/`CAC`, no son
opcionales): `q` (`return_bps`) y `recovery_pct_bps` entran en `A` y en
`Loss_postdel`; una lectura de `r_star` sin `q` del escenario está
incompleta, y el `r_star_simplified_bps` solo diagnostica el caso `q = 0`.
La mezcla prepago/COD y la tarifa de pasarela entran vía
`collection_fee_expected_cop`: cualquier cambio de mezcla declarado es
también una variante a registrar si se prueba.

Sesgo que esta sección existe para evitar: presentar la base como
«esperado» y el resto como decoración. La salida honesta de una primera
evaluación es la banda: qué sobrevive a conservador, qué depende de un
parámetro, y qué ni siquiera computa todavía.

---

## 7. Qué NO se puede afirmar

Con esta evaluación — costes **declarados** en una configuración con SHA
concreto y tasas de escenario — está prohibido afirmar:

- **Margen confirmado (ni «margen» a secas).** `E_CM_ship_cop` y `CM_kept_cop`
  son salidas de un modelo con supuestos declarados (configuración,
  posiblemente provisional). Sin liquidación real de pedidos no existe
  margen de Bakatá en ninguna fila, por bonito que sea el número.
- **Demanda, ventas o probabilidad de éxito.** El catálogo observado no
  contiene ventas; BOS/Pareto miden estructura interna (stock mostrado,
  dispersión, coherencia), no demanda ni competencia externa. Ninguna
  categoría de §5 es una probabilidad de vender.
- **Que un escenario es una medición.** `conservative/base/favorable` son
  haces coherentes de tasas declaradas para explorar equilibrios
  (`CAC_max`, `r_star`), no observaciones. «Base» no es el pronóstico: es el
  escenario titular para conteos y el centro de la banda reportada.
- **Que `computed` valida los costes.** `computed` solo afirma que la
  declaración fue completa y dentro de rango en esa instantánea. Si la
  declaración está mal mapeada, el motor computa el error con precisión
  entera (§6, `C_acq`).
- **Que `insufficient_cost_data` es un cero o un rechazo.** Es ausencia de
  declaración (§3.3). Convertirla en 0 fabricaría veredictos (§4.2).
- **Que capa 1, `O` alto o `spread` alto implican economía.** La dispersión
  sugerido−mostrado es posicionamiento (§3.2); la capa ordena revisión
  (§4.1). Ninguna de las tres rescata una fila D ni hunde una A sin los
  números de §3.4.
- **Autorización comercial alguna.** Toda fila persiste
  `commercial_authorized = false`. Esta evaluación no publica productos, no
  crea campañas, no gasta CAC real y no envía pedidos; cualquier paso
  posterior requiere autorización explícita separada y pruebas en sandbox,
  fuera del alcance de este procedimiento.

Frase de cierre obligatoria en todo informe derivado: «resultados de modelo
con costes y tasas declarados en la configuración `<SHA>` sobre la población
`<population_sha256>`; no son mediciones de ventas ni márgenes liquidados».

---

## 8. Checklist paso a paso y registro de evidencia

### 8.1 Checklist (en orden; no saltar la línea base)

1. **Congelar la población de referencia.** Anotar etapa 1: `rules_version`
   vigente y conteo `apto` verificado (contexto esperado: 372; manda el
   conteo leído, §1.1).
2. **Capturar la línea base persistida** (§2.1): `summarize()` completo +
   `countsByLayer`, con `population_sha256`, `stage2_config_sha256`,
   `evaluated_at` y checkpoint vigente si existe. Guardar el JSON.
3. **Verificar la configuración de costes.** Confirmar carga válida (o
   esqueleto, §1.3), `config_version` de rentabilidad, `provisional`
   sí/no, estado de procedencia (`current/stale/absent`) y ambos SHA.
   Registrar los tres escenarios declarados (`r`, `q`, `CAC_d`, `recovery`)
   y qué bundles/unidades cubren. **Si no hay costes cargados, el resto del
   checklist es solo diagnóstico de `missing_codes`: no se decide.**
4. **Simular sin escribir** (§2.2): `wp bakata-stage2 eval --simulate`
   (o variante en memoria `simulateCandidate` para candidatas (§6)).
   Registrar el JSON íntegro: `valid`, disponibilidad
   `computed/insufficient` (sobre `apto_count`), anomalías y conteos por
   capa/gate. Con `anomalies > 0` o `valid = false`: parar y diagnosticar.
5. **Leer el detalle por escenario (§3)** sobre la simulación/instantánea:
   por producto, triple completa + `status` + `missing_codes` + flags;
   chequeo manual con la regla de redondeo (§3.1) de al menos tres casos:
   uno computado claro (A), uno borde (B) y uno insuficiente (C), mostrando
   numerador/denominador (§4.3).
6. **(Solo en ventana autorizada) Escribir** (§2.3 o §2.5), con
   `memory_limit = 512M` (§2.4): capturar stdout/stderr completos. Fuera de
   ventana autorizada, el paso 6 no existe y las decisiones se toman sobre
   simulación, etiquetadas como tales.
7. **Releer y reconciliar:** `summarize()` + `countsByLayer` post-corrida;
   comparar `population_sha256` y `stage2_config_sha256` con la línea base
   (paso 2). Si la población cambió, tratar como instantánea nueva (§2.3) y
   reclasificar desde cero; no mezclar conteos.
8. **Aplicar las reglas de decisión (§5)** en orden de cola (§4.1):
   A/B/C/D por identidad, con la plantilla de §3.4 y sin comparar filas no
   computadas (§4.2). Toda fila C lleva su código de cierre y responsable
   de declaración.
9. **Ejecutar la sensibilidad obligatoria (§6):** `r`, `CAC`, zona de envío
   y mapeo de `C_acq` (una variante por parámetro, resto fijo; declarar qué
   vía se usó y qué no se pudo probar). Registrar volteos y migraciones.
10. **Cerrar con el registro de evidencia (§8.2)** y la frase de §7. Sin
    registro, la evaluación no ocurrió a efectos de decisión.

### 8.2 Registro de evidencia (plantilla; una fila por corrida)

Guardar los JSON completos como artefacto operativo privado (sin secretos
ni datos personales; este procedimiento no los versiona en Git) y resumir
aquí, por corrida:

| Campo | Valor a registrar |
|---|---|
| Fecha y hora (UTC) + operador + ventana autorizada (sí/no) | |
| Comando exacto ejecutado (de §2.2/§2.3/§2.5) y código de salida | |
| Población: `population_sha256`, `population`/`apto_count` o `total_aptos_evaluated` leído, `anomalies`, `prequal_rules_version`, `prequal_config_sha256` (si aplica) | |
| Configuración: `stage2_config_sha256`, `config_version` de rentabilidad, SHA de rentabilidad, `provisional`, procedencia de costes | |
| BOS: `bos_version`, umbrales `floor_confidence`/`ceiling_risk` (o «sin configurar») | |
| Escenarios declarados: por escenario `(refusal_bps, return_bps, cac_cop_per_dispatched, recovery_pct_bps)` | |
| Disponibilidad: `computed / N` y `insufficient_cost_data / N` (del resumen y por escenario desde el detalle), `counts_by_layer`, conteos de gates | |
| Faltantes dominantes: conteo por `missing_codes` (peor escenario y por escenario) | |
| Decisiones: `n / N` en A, B, C y D (§5), con lista de identidades por categoría | |
| Sensibilidad (§6): variantes ejecutadas, vía usada, volteos y migraciones por parámetro | |
| Chequeos manuales (paso 5): identidades y reproducción con numerador/denominador | |
| Incidencias: fallos, reintentos, discrepancias de población, comparaciones no hechas y por qué | |
| Artefactos: rutas privadas de los JSON de simulación/corrida y de este registro | |

Ejemplo de cita de decisión conforme a §4.3/§5 (marcadores, sin valores):
«`<identity>`: A — conservador `E=<E> COP (r=<r>, q=<q>, CAC_d=<cac>)`,
`CAC_max=<m> ≥ CAC_d`, `r_star=<r*> bps ≥ r`; base `E=<E> …`; favorable
`E=<E> …`; sin `missing_codes`; SHA población `<…>`, costes `<…>`.»

---

## 9. Referencias

- `wp-content/plugins/bakata-core/src/Intelligence/CommercialProfitability.php`
  — fórmulas, fail-closed de adquisición/logística/cobro, `missing_codes`,
  banderas y `sweepRefusal` (§3, §6).
- `wp-content/plugins/bakata-core/src/Intelligence/CommercialStage2Store.php`
  — CLI `bakata-stage2 eval [--simulate]`, semántica de instantánea,
  checkpoint, `runAll()`/`simulateCandidate()`, `summarize()`,
  `listQueue()`, `getResult()` (§1–§2, §4).
- `scripts/run-bakata-stage2-eval.php` — vía sin WP-CLI, `memory_limit` 512M
  y salida JSON (§2.4–§2.5).
- `INTELLIGENCE-PRODUCT-SELECTION-METHODOLOGY.md` §3 (economía unitaria COD,
  trampa de `display_price`, rangos **atribuidos** de literatura — contexto
  para escenarios, nunca tarifas Bakatá — y ranking de sensibilidad §3.3) y
  §8 (barridos, tornado OAT, tablas dos-vías, escenarios etiquetados) (§6).
- `docs/intelligence-stage3-pilot-plan.md` §1 — cola persistida sobre los
  372 `apto`; tamaño de capa siempre leído del SHA vigente, nunca constante
  (§1.1–§1.2).
