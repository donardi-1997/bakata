# Guía de configuración de costes comerciales — Intelligence (etapa 2)

**Para quién:** el operador que debe declarar los costes comerciales en
Intelligence, sección **Rentabilidad y oportunidad (etapa 2)** (`#bk-stage2`).

**Qué hace esta guía:** dice dónde obtener cada dato, en qué campo exacto del
contrato de WordPress va, en qué unidad, con qué clase de procedencia y si
Bakatá puede recuperarlo solo o lo debe aportar el propietario del dato.

**Fuentes de esta guía** (consultadas el **2026-12-16**):

- `wp-content/plugins/bakata-core/src/Intelligence/CommercialProfitability.php`
  — motor de rentabilidad etapa 2 (docblock y `validateConfig()`).
- `wp-content/plugins/bakata-core/src/Intelligence/CommercialCostDeclaration.php`
  — grupos, etiquetas y clases de procedencia de la declaración del operador.
- `docs/intelligence-cost-configuration-proposal-2026-12-16.md` — propuesta de
  configuración inicial con tarifas públicas verificadas y pendientes
  contractuales.
- `INTELLIGENCE-PRODUCT-SELECTION-METHODOLOGY.md` §3 — trampas de la economía
  unitaria COD, rangos atribuidos (que **no** son tarifas de Bakatá) y ranking
  de sensibilidad.
- Panel Intelligence etapa 2 (`FunnelPanel.php`, `#bk-stage2`) — textos de la
  interfaz: propuesta inicial, simulación y declaración estructurada.

> **Regla central (fail-closed):** un campo vacío/`null` significa
> **«sin dato»**, nunca cero. Sin costes confirmados el motor devuelve
> `insufficient_cost_data`: ese es el comportamiento correcto y esperado
> (propuesta, §6). Nada se fabrica ni se infiere.

> **Esta guía no inventa tarifas.** Lo publicado se cita con la propuesta del
> 2026-12-16 y las fuentes oficiales allí referenciadas. Lo no publicado queda
> como **pendiente contractual** hasta que el operador lo tenga por acuerdo.

---

## 1. Dónde obtener cada dato

### 1.1 Dropi (app del proveedor)

| Dato buscado | Dónde se ve | Campo de Bakatá al que alimenta | Advertencia |
|---|---|---|---|
| Precio de coste unitario pagadero por unidad | Ficha del producto en la app de Dropi | `acquisition_unit_costs_cop` (por `identity`/`external_id`) | Solo entra si el operador declara `acquisition.mode = sale_price_payable` (ver §2). Coste por SKU: **pendiente contractual** hasta confirmarlo ficha a ficha. |
| Precio sugerido de la ficha | Ficha del producto en la app de Dropi | Se almacena en etapa 1 como `suggested_price` | Es posicionamiento frente a la sugerencia del proveedor, **no margen**. El motor etapa 2 ni siquiera lo lee (§6). |
| Stock y bodega | Ficha del producto / catálogo del proveedor | `display_stock` y `warehouse` (etapa 1, ya almacenados) | El stock desconocido no es cero (§6). La etiqueta exacta de bodega es la clave de `logistics.by_warehouse`. |
| Flete y recaudo de referencia | Calculadora de envíos de la app, por transportadora, zona, peso y valor | Insumo para decidir `logistics.default.*` y/o paquetes por bodega | La calculadora da valores por ruta/peso; el contrato WP no tiene dimensión de zona: el operador debe definir la política para colapsarlo a un único `outbound_cop` por paquete (§5, §6). |
| Comisión de plataforma por pedido (% y/o fijo) y condiciones | Acuerdo/plan vigente con Dropi — **Términos §8.1** (**referencia no verificada con las fuentes del repo; a confirmar con el acuerdo**) | `acquisition.platform_fee_pct_bps` y `acquisition.platform_fee_fixed_cop` | **Pendiente contractual**: la propuesta (2026-12-16) no encontró tarifa pública de comisión por pedido; varía según plan/acuerdo. |
| Inscripción y mensualidad | Página pública de la solución para dropshippers | Contexto, **no** es el fee por pedido | Verificado el 2026-12-16: registro gratis y sin mensualidad (COP 0) según `dropi.co/soluciones-para-dropshippers`. Esto **no** implica comisión por pedido de cero. |

Lectura práctica:

1. Abre la ficha del producto en Dropi y anota, por SKU: precio a pagar por
   unidad, precio sugerido, stock visible y bodega.
2. El precio sugerido queda como referencia de posicionamiento. **No lo uses
   como coste ni como margen.**
3. El precio pagadero por unidad solo se declara en
   `acquisition_unit_costs_cop` si tu acuerdo/plan confirma que ese es el
   precio que Bakatá paga por unidad despachada
   (`sale_price_payable`). Si no estás seguro, deja el modo en `unknown` y el
   campo pendiente: el motor no calculará adquisición.
4. Usa la calculadora de envíos para conocer el flete/recaudo según
   transportadora, pero recuerda que el contrato guarda **un** paquete
   `logistics.default` y, opcionalmente, un paquete completo por bodega
   exacta. No hay campo de zona ni de peso.

### 1.2 Mercado Pago Colombia (gateway de prepago)

| Dato buscado | Dónde se verifica | Campo de Bakatá | Estado según propuesta 2026-12-16 |
|---|---|---|---|
| Comisión de checkout por velocidad de liquidación | Página oficial de checkout de Mercado Pago Colombia y ayuda 33392; contrastar con lo que muestra tu cuenta | `gateway.pct_bps` + `gateway.fixed_cop` | Dinero al instante: **329 bps + 800 COP + IVA** · 7 días: 299 bps + 800 COP + IVA · 14 días: 279 bps + 800 COP + IVA; sin coste fijo mensual. Fuente citada: `mercadopago.com.co/herramientas-para-vender/check-out`; ayuda 33392. |
| Medios cubiertos por esa tarifa | Tu cuenta de Mercado Pago y la página oficial de checkout/ayuda | Decide qué tarifa única representa a `gateway.*` | El contrato WP admite **una sola** tarifa (% + fijo). Si tu tarifa varía por medio, elige la velocidad/medios realmente aplicables a Bakatá y decláralo; no promedies en silencio. |
| IVA sobre la comisión | Página oficial («+ IVA») y confirmación con tu contador | **Sin campo en el contrato** | La propuesta inicial carga `gateway = 329 + 800` **sin IVA** porque el contrato no tiene campo de IVA. No metas el IVA dentro del fijo ni lo des por incluido sin declararlo. |
| Retenciones (ReteFuente, IVA e ICA) | Tu régimen ante la DIAN y tu contador | **Sin campo en el contrato** | Pendiente fiscal según régimen DIAN (propuesta, §2). No ocultarlas en `gateway.fixed_cop`. |

Notas de operador:

- Elige **una** velocidad de liquidación (inmediata, 7 días o 14 días) y
  declara esa fila. La propuesta inicial de hipótesis usa la inmediata
  (329 bps + 800 COP) solo como punto de partida simulable.
- La clase sugerida del grupo `gateway` es **tarifa verificada**: exige
  `source_ref` + `captured_on` (fecha). Anota en la referencia el documento,
  carpeta o ticket donde guardas la captura de la página oficial/cuenta,
  sin URL ni datos personales (§5.2).
- El gateway solo se cobra sobre la fracción prepaga. Si declaras
  `prepaid_mix_bps > 0` sin tarifa gateway, el motor marca
  `gateway_fee_unknown`; si declaras gateway sin mezcla, marca
  `prepaid_mix_unknown` (§2).

### 1.3 Transportadora (mensajería y recaudo COD)

| Dato buscado | Dónde se obtiene | Campo de Bakatá | Estado según propuesta 2026-12-16 |
|---|---|---|---|
| Recaudo COD en % («Pago en Casa») | Tarifario oficial de la transportadora elegida | `logistics.default.cod_pct_bps` (y por bodega si aplica) | **Interrapidísimo: 5% publicado = 500 bps** (Tarifario v6, págs. 1 y 5; T&C Portal de Autogestión v6, vigente 2026-06-30). |
| Componente fijo del recaudo COD | Acuerdo comercial con la transportadora | `cod_fixed_cop` | **Pendiente contractual.** La propuesta deja constancia de que las páginas públicas de Coordinadora no aplican a contraentrega y que el recaudo se pacta por acuerdo. |
| Sobreflete por valor declarado | Tarifario de la transportadora | Contexto para decidir el valor declarado; **no** va tal cual a un campo | Interrapidísimo: 2% mensajería/carga exprés (1% carga terrestre). Coordinadora: manejo 1% del valor declarado. El contrato solo admite `insurance_cop` **plano en COP**: un % no se mete en un campo de pesos (§6). |
| Flete de salida por zona/peso | Tarifario y calculadora de la transportadora | `outbound_cop` | Publicado solo por tramos (p. ej. Interrapidísimo primer kilo: Local 7.900 · Regional 11.600 · Nacional metropolitano 17.600 · Nacional municipal 20.000 · Difícil acceso 31.000 COP). El contrato no tiene zona: requiere decisión del operador (§1.1, §5). |
| Kilo adicional y peso volumétrico | Tarifario oficial | Insumo de la política de `outbound_cop` | Interrapidísimo: alto×ancho×largo (cm) ÷ 6.000, se cobra el mayor redondeando al kilo siguiente; kilo adicional según trayecto (3.800–22.000 COP). |
| Seguro | Acuerdo con la transportadora | `insurance_cop` | **Pendiente contractual** (valor plano para la mayoría; el contrato solo admite `insurance_cop` plano). |
| Flete de devolución | Acuerdo/T&C de la transportadora | `return_freight_cop` | **Pendiente contractual**, salvo condiciones concretas publicadas (p. ej. Servientrega: no reclamado = doble flete; causales del cliente = 100% del envío + 50%, según su web de preguntas frecuentes citada en la propuesta). |
| Otras transportadoras de referencia | Páginas oficiales citadas en la propuesta | Solo si el operador la elige como transportadora asumida | Coordinadora (≤5 kg: 1–2 kg Local 9.000 · Regional 10.450 · Nacional 17.830 · Zonal 25.750 · Otros 27.560 COP; 1% por valor declarado) y Envía (recaudo hasta 2 SMMLV por envío). Son contexto público, no tarifa de Bakatá hasta que se adopten. |

El recaudo COD completo de **un** pedido COD conservado se calcula en el
motor como:

```text
cod_fee_cop = cod_fixed_cop + bpsAmount(P, cod_pct_bps) + insurance_cop
```

donde `P` es el `display_price` (monto pagado en la puerta). Tu `%` va en
`cod_pct_bps` (5% → **500**), el fijo en `cod_fixed_cop` y el seguro plano en
`insurance_cop`. Los tres deben estar declarados; si falta cualquiera, el
motor marca `logistics_cod_unknown`.

---

## 2. Tabla campo por campo del contrato WP

Ruta exacta del contrato `bakata-commercial-profitability-v1`
(`CommercialProfitability::defaultConfig()` / `validateConfig()`).
Clases de procedencia según `CommercialCostDeclaration::CLASSES`:

- `verified_tariff` — **Tarifa verificada (fuente y fecha)**: exige
  `source_ref` y `captured_on`.
- `estimate` — **Estimación interna**: sin fuente obligatoria.
- `assumption` — **Supuesto de escenario**: sin fuente obligatoria.
- Un `null` en el campo se queda **pendiente** aunque el grupo tenga clase.

Conversión rápida: **250 bps = 2,50 % · 500 bps = 5,00 % · 329 bps = 3,29 % ·
10.000 bps = 100 %**. Pesos COP siempre enteros, sin decimales.

### 2.1 Adquisición y plataforma (grupo `acquisition`, clase sugerida: `verified_tariff`)

| Ruta exacta | Significado | Unidad | Dónde se obtiene | Clase de procedencia | ¿Automático o propietario? |
|---|---|---|---|---|---|
| `acquisition.mode` | Declara si el coste unitario es el precio de venta pagadero. Solo `sale_price_payable` habilita el cálculo de adquisición; `unknown` es el esqueleto «no declarado» | Enum: `sale_price_payable` \| `unknown` | Acuerdo/plan con Dropi y lectura de la ficha (§1.1) | Tarifa verificada (grupo) | **Propietario.** Bakatá no lo infiere de campos almacenados. |
| `acquisition.platform_fee_pct_bps` | Porcentaje de comisión de plataforma sobre el coste unitario | bps (ej. 250 = 2,50 %) | Acuerdo/plan (Términos §8.1, **referencia no verificada con las fuentes del repo; a confirmar con el acuerdo**). **Pendiente contractual** | Tarifa verificada (grupo) | **Propietario.** Un cero genuino se declara `0`; nunca se infiere. |
| `acquisition.platform_fee_fixed_cop` | Comisión fija de plataforma por unidad | COP entero | Acuerdo/plan (Términos §8.1, **referencia no verificada con las fuentes del repo; a confirmar con el acuerdo**). **Pendiente contractual** | Tarifa verificada (grupo) | **Propietario.** Ambos fees deben declararse para computar `C_acq = unidad + bpsAmount(unidad, pct) + fijo`. |
| `acquisition_unit_costs_cop` | Mapa `identity`/`external_id` → coste unitario declarado por SKU/producto | COP entero por entrada (mapa JSON) | Ficha Dropi: precio pagadero por unidad (§1.1) | Tarifa verificada (grupo `acquisition`) | **Propietario** en el valor. La clave (`identity`/`external_id`) sí sale del catálogo ya almacenado. |

### 2.2 Logística por defecto (grupo `logistics_default`, clase sugerida: `verified_tariff`)

| Ruta exacta | Significado | Unidad | Dónde se obtiene | Clase de procedencia | ¿Automático o propietario? |
|---|---|---|---|---|---|
| `logistics.default.outbound_cop` | Flete de salida `F_out` por pedido despachado | COP entero | Tarifario/calculadora de la transportadora + política zona/peso del operador (§1.3) | Tarifa verificada (grupo) | **Propietario.** Publicado por tramos; el contrato guarda un único valor por paquete. |
| `logistics.default.return_freight_cop` | Flete de devolución `F_ret` (entra en pérdidas RTO y post-entrega) | COP entero | Acuerdo/T&C de la transportadora. **Pendiente contractual** salvo condiciones publicadas concretas | Tarifa verificada (grupo) | **Propietario.** |
| `logistics.default.cod_fixed_cop` | Componente fijo del recaudo contraentrega | COP entero | Acuerdo comercial con la transportadora. **Pendiente contractual** | Tarifa verificada (grupo) | **Propietario.** |
| `logistics.default.cod_pct_bps` | Componente variable del recaudo COD sobre `P` | bps (5 % = **500**) | Tarifario oficial. Interrapidísimo «Pago en Casa»: 500 bps publicado (2026-12-16) | Tarifa verificada (grupo) | **Público pero debe declararse.** La propuesta inicial lo trae precargado como hipótesis de transportadora asumida; no se persiste solo. |
| `logistics.default.insurance_cop` | Seguro plano incluido en el recaudo COD | COP entero (plano) | Acuerdo con la transportadora. **Pendiente contractual** | Tarifa verificada (grupo) | **Propietario.** El sobreflete en % no se convierte a este campo plano sin decisión/extensión expresa. |

### 2.3 Logística por bodega (grupo `logistics_by_warehouse`, clase sugerida: `verified_tariff`)

| Ruta exacta | Significado | Unidad | Dónde se obtiene | Clase de procedencia | ¿Automático o propietario? |
|---|---|---|---|---|---|
| `logistics.by_warehouse` | Mapa etiqueta exacta de bodega → paquete completo (`outbound_cop`, `return_freight_cop`, `cod_fixed_cop`, `cod_pct_bps`, `insurance_cop`) | Mapa JSON: COP enteros y `cod_pct_bps` en bps | Etiqueta exacta: catálogo ya almacenado (`warehouse`). Valores: tarifario/acuerdo por bodega (§1.3) | Tarifa verificada (grupo) | **Mixto.** La etiqueta puede salir del catálogo; el paquete lo declara el propietario. Si la bodega del producto coincide con una etiqueta, ese paquete **reemplaza por completo** al `default`: los `null` internos son faltantes, nunca se rellenan campo a campo desde el default. |

### 2.4 Embalaje y manipulación (grupo `handling`, clase sugerida: `estimate`)

| Ruta exacta | Significado | Unidad | Dónde se obtiene | Clase de procedencia | ¿Automático o propietario? |
|---|---|---|---|---|---|
| `handling.packaging_cop` | Coste de embalaje por pedido despachado `K_pack` | COP entero | Estimación interna del operador (insumos, caja, protección) | Estimación interna | **Propietario** (estimación interna). |
| `handling.handling_cop` | Coste de manipulación por pedido `K_handle` | COP entero | Estimación interna del operador (empaque operativo por pedido) | Estimación interna | **Propietario** (estimación interna). |

### 2.5 Mezcla de prepago y gateway (grupos `prepaid_mix` / `gateway`)

| Ruta exacta | Significado | Unidad | Dónde se obtiene | Clase de procedencia | ¿Automático o propietario? |
|---|---|---|---|---|---|
| `prepaid_mix_bps` | Fracción de pedidos pagados por anticipado. El motor pondera: `gateway_fee = bpsAmount(tarifa_gateway, mezcla)` y `cod_fee_esperado = bpsAmount(cod_fee, 10000 − mezcla)`; `CM_kept` resta solo la suma esperada, nunca ambas tarifas completas | bps (10.000 = 100 %) | Juicio/estimación del operador sobre su mezcla real de pago (§5). Caso COD puro: `0`, o `null` con `gateway = null` | Estimación interna (grupo `prepaid_mix`) | **Propietario** (juicio del operador). |
| `gateway.pct_bps` | Porcentaje del gateway de prepago sobre `P` | bps (329 = 3,29 %) | Página oficial/cuenta de Mercado Pago según velocidad elegida (§1.2): instante 329 · 7 días 299 · 14 días 279 | Tarifa verificada (grupo `gateway`) | **Público pero debe declararse**, con `source_ref` + `captured_on`. |
| `gateway.fixed_cop` | Cargo fijo del gateway por transacción prepaga | COP entero (800 en las tres velocidades publicadas) | Página oficial/cuenta de Mercado Pago (§1.2) | Tarifa verificada (grupo `gateway`) | **Público pero debe declararse.** Ojo: la tarifa publicada es «+ IVA»; el campo no representa IVA (§1.2). |

### 2.6 Escenarios (grupos `scenarios.conservative` / `scenarios.base` / `scenarios.favorable`, clase sugerida: `assumption`)

Los tres escenarios llevan **exactamente** las mismas cuatro rutas:

| Ruta exacta | Significado | Unidad | Dónde se obtiene | Clase de procedencia | ¿Automático o propietario? |
|---|---|---|---|---|---|
| `scenarios.*.refusal_bps` | Rechazo/RTO `r` por pedido despachado | bps | Supuesto etiquetado del operador. Anclas de la metodología §3.2 (convergencia CO 15–30 %) usadas por la propuesta inicial: 3000 / 2200 / 1500 | Supuesto de escenario | **Propietario** (juicio). Nunca una medición. |
| `scenarios.*.return_bps` | Devolución post-entrega `q` por pedido entregado | bps | Supuesto etiquetado del operador. La propuesta inicial lo deja `null`: la metodología no aporta ancla | Supuesto de escenario | **Propietario** (juicio). |
| `scenarios.*.cac_cop_per_dispatched` | Coste de adquisición de cliente por pedido **despachado** `CAC_d` | COP entero | Supuesto etiquetado del operador. Ancla de la propuesta: claim de operador CO 20.000–30.000 COP (30000 / 25000 / 20000) | Supuesto de escenario | **Propietario** (juicio). |
| `scenarios.*.recovery_pct_bps` | Valor recuperable tras devolución post-entrega, sobre `P`: `recovery_value = bpsAmount(P, recovery_pct_bps)` | bps | Supuesto etiquetado del operador. La propuesta inicial lo deja `null`: sin ancla en la metodología | Supuesto de escenario | **Propietario** (juicio). |

No hay escenario «mezclado»: el motor reporta `conservative`, `base` y
`favorable` lado a lado, **nunca promediados** (docblock de
`CommercialProfitability`).

### 2.7 Provisionalidad (raíz del contrato)

| Ruta exacta | Significado | Unidad | Dónde se obtiene | Clase de procedencia | ¿Automático o propietario? |
|---|---|---|---|---|---|
| `provisional` | Marca si la configuración es provisional. La propuesta inicial nace con `true`; el panel muestra «Provisional hasta declarar costes reales» | Booleano | Decisión del operador al guardar la declaración | — (raíz, no grupo de procedencia) | **Propietario.** Mantener en `true` hasta revisión/aprobación expresa; pasar a no provisional por la vía estructurada exige la configuración completa que impone `CommercialCostDeclaration::buildConfig()` — la vía JSON solo ejecuta `validateConfig()` y no comprueba completitud. |

Notas de validación que afectan al operador:

- El motor es **fail-closed**: claves exactas en cada nivel, enteros
  estrictos (nada de flotantes), bps entre 0 y 10.000 y dinero entre 0 y
  10.000.000.000 COP. Si la configuración es inválida, no se guarda ningún
  cambio.
- `defaultConfig()` no inventa ninguna tarifa: todo coste en `null`, modo
  `unknown`, `provisional = true`.
- En el formulario estructurado, campo vacío = `null` = pendiente; **no se
  transforma en cero**.

---

## 3. Regla de unidades: pesos WP ≠ centavos Python

> **El motor de WordPress usa PESOS COP enteros (no centavos) y bps.**
> Los contratos de experimentación en Python usan **centavos COP**.
> No los confundas al copiar valores de un contrato a otro.

| Concepto | WordPress etapa 2 (`CommercialProfitability`) | Contratos de experimentación Python (centavos) |
|---|---|---|
| Flete de 7.900 COP | `7900` | `790000` |
| Cargo fijo gateway de 800 COP | `800` | `80000` |
| Precio de 49.900 COP | `49900` | `4990000` |
| 5 % de recaudo | `500` bps | `500` bps (el bps es la misma convención; lo que cambia es el dinero) |
| 3,29 % de gateway | `329` bps | `329` bps |

Consecuencias prácticas:

- El dinero va en **pesos COP enteros** y los porcentajes en **bps enteros,
  nunca flotantes** (docblock del motor). No hay aritmética flotante en este
  motor.
- Si copias un importe de un contrato Python (centavos) a `#bk-stage2` tal
  cual, inflas el coste ×100. Y al revés: un importe WP pegado en Python
  queda ÷100.
- Ejemplo de conversión segura: lee el valor en pesos en la fuente
  («800 COP»), escríbelo como `800` en WP y, solo si el destino Python lo
  exige, multiplícalo por 100 allí.

---

## 4. Simulación provisional en Intelligence

La simulación sirve para **leer sensibilidad**, no para confirmar costes.
Flujo en el panel (`#bk-stage2`):

1. **Cargar propuesta inicial (hipótesis).** El enlace —que vive en el
   formulario JSON— precarga (sin guardar) únicamente la parte de
   rentabilidad del JSON (el campo `profitability` de la configuración
   completa que muestra ese formulario) con la propuesta de
   `CommercialCostDeclaration::initialProposal()` y avisa: *«mezcla tarifas
   verificadas (Interrapidísimo 5 % COD; Mercado Pago 329 bps + 800 COP) con
   HIPÓTESIS de escenario. Simula y revisa; no la guardes como coste
   confirmado sin aprobación»*. Todo lo demás viene en `null` (adquisición,
   fletes, fijos, seguro, devoluciones, embalaje, mezcla prepaga y la mitad
   de los escenarios).
2. **Revisar/ajustar valores donde vayas a simular.** Para la simulación,
   ajusta el textarea `config` del **formulario JSON**, sabiendo que vacío
   (`null`) = pendiente; completa solo lo que puedas sostener con la fuente
   correspondiente (§§1–2, §5.2). La **Declaración estructurada de costes**
   es un formulario separado y solo ofrece «Validar y guardar declaración»:
   lo que escribas ahí no se simula tal cual — sin guardarlo, la simulación
   no lo lee.
3. **Simular escenarios (no guarda).** El botón vive en el **formulario
   JSON** y publica solo el textarea `config`: simula ese JSON sobre la
   población vigente **sin escribir filas ni checkpoint** (y sin leer los
   campos de la declaración estructurada): al volver, el panel muestra el
   resumen «Simulación de escenarios (sin guardar)» con la huella
   `Config SHA` y `población SHA` de lo simulado.
4. **Leer el resumen simulado:**

   | Cifra de la simulación | Qué significa |
   |---|---|
   | **Población** | Observaciones vigentes consideradas en la simulación. |
   | **Aptos** | Observaciones aptas en etapa 1 (la etapa 2 trabaja sobre ellas). |
   | **Rentabilidad calculada** | Cuántos aptos obtuvieron rentabilidad **computada** en escenario base con la configuración simulada. |
   | **Datos insuficientes** | Cuántos aptos quedaron en `insufficient_cost_data` por costes pendientes (escenario base). Con la propuesta inicial esto es lo esperable: faltan adquisición, fletes y fijos. |
   | **Capas simuladas** (Capa N) | Reparto por capa Pareto **simulada**. Es orden de revisión, no una garantía de margen ni una recomendación de compra. |

5. **Leer por producto (cuando haya cálculo):** `E_CM_ship_cop` es la
   contribución esperada por pedido despachado tras rehúso `r` y devoluciones
   `q`; `CAC_max_cop` es el CAC por despachado de equilibrio (con CAC = 0 el
   resultado ya pierde si es ≤ 0); `r_star_bps` es la tasa de rechazo de
   equilibrio. Los tres solo aparecen cuando el estado es `computed`; los
   componentes individuales pueden mostrarse aunque falte algún coste.
   Ningún resultado se presenta como utilidad neta.

> **Regla de oro:** **nunca guardar la hipótesis como coste confirmado sin
> aprobación.** Guardar (configuración JSON o «Validar y guardar
> declaración») persiste la configuración y su procedencia etiquetada; la
> propuesta inicial es un andamio de simulación con `provisional = true`.
> Si al simular todo sale `insufficient_cost_data`, el sistema no está
> roto: está diciendo que faltan declaraciones reales.

---

## 5. Clasificación: automático vs. propietario

### 5.1 Qué puede recuperarse del catálogo ya almacenado (etapa 1)

Las filas normalizadas de etapa 1 ya traen: identidad, `external_id`, SKU,
tienda, título, **precio mostrado** (`display_price`), **precio sugerido**
(`suggested_price`), **stock mostrado**, categorías, **bodega**
(`warehouse`) y fecha de observación.

Ojo con el alcance: para la economía unitaria etapa 2 el motor solo usa
`display_price` como `P` (más identidad/`external_id`/`warehouse` para buscar
coste unitario y paquete por bodega). El precio sugerido, el stock, las
categorías y la tienda **no** entran en la fórmula — sirven como contexto de
precalificación y de lectura del operador.

### 5.2 Qué es público pero debe declararse (tarifa verificada)

La procedencia se declara **por grupo** en el formulario
(`CommercialCostDeclaration::groups()`). Para usar la clase
`verified_tariff` hacen falta `source_ref` (referencia privada opaca:
documento, carpeta o ticket; sin URL, espacios ni datos personales) y
`captured_on` (fecha de captura, `YYYY-MM-DD`). Esto etiqueta la evidencia;
no la autentica ni consulta la fuente por ti.

| Grupo / clase sugerida | Ayuda del contrato | Ejemplos públicos declarables (2026-12-16) |
|---|---|---|
| `acquisition` — `verified_tariff` | «Modo declarado y fees de plataforma según acuerdo/plan vigente» | Solo con acuerdo/plan en mano (§8.1 de Términos, **referencia no verificada con las fuentes del repo; a confirmar con el acuerdo**); la inscripción/mensualidad 0 es pública, pero no es la comisión por pedido. |
| `logistics_default` — `verified_tariff` | «Tarifa de transportador con fecha de captura: flete, devolución, recaudo COD y seguro» | Interrapidísimo COD 5 % (500 bps); fletes por tramo publicados como insumo de política. |
| `logistics_by_warehouse` — `verified_tariff` | «Sobrescribe el paquete completo por bodega exacta; null dentro del paquete = pendiente» | Tarifas por bodega que el operador adopte por acuerdo/calculadora. |
| `gateway` — `verified_tariff` | «Tarifa publicada del proveedor de pagos con fecha de captura» | Mercado Pago por velocidad de liquidación: 329/299/279 bps + 800 COP (+ IVA fuera del contrato). |

### 5.3 Qué es contractual (requiere al propietario/acuerdo)

Queda **pendiente contractual** hasta tener acuerdo, aunque exista tarifa
pública parcial de referencia (§§1–2):

- Comisión de plataforma Dropi por pedido (`platform_fee_pct_bps` y
  `platform_fee_fixed_cop`) según plan/acuerdo.
- Coste unitario por SKU (`acquisition_unit_costs_cop`).
- Flete de devolución (`return_freight_cop`), salvo condiciones publicadas
  concretas de la transportadora elegida.
- Componente fijo de recaudo (`cod_fixed_cop`) y seguro plano
  (`insurance_cop`) por transportadora.
- Flete de salida único por paquete (`outbound_cop`): la tarifa pública es
  por zona/peso; hace falta la política del operador (transportadora,
  servicio por bodega, zona, peso/volumen y valor declarado).

### 5.4 Qué es juicio del operador (estimación / supuesto etiquetado)

| Grupo / clase sugerida | Campos | Naturaleza |
|---|---|---|
| `handling` — `estimate` | `handling.packaging_cop`, `handling.handling_cop` | Estimación interna por pedido despachado. |
| `prepaid_mix` — `estimate` | `prepaid_mix_bps` | Fracción estimada de pedidos prepagos; juicio sobre la mezcla real de Bakatá. |
| `scenarios.conservative` / `scenarios.base` / `scenarios.favorable` — `assumption` | `refusal_bps`, `return_bps`, `cac_cop_per_dispatched`, `recovery_pct_bps` | Supuestos etiquetados r/q/CAC/recuperación; **nunca mediciones**. La propuesta inicial solo trae anclas para `r` y CAC; `q` y recuperación quedan `null`. |

Resumen de una línea: **Bakatá ya tiene el catálogo; las tarifas públicas se
declaran con fuente y fecha; lo contractual lo aporta el acuerdo; y los
escenarios son juicio etiquetado del operador.**

---

## 6. Errores comunes

| Error | Por qué está mal | Qué hacer en su lugar |
|---|---|---|
| Tomar `suggested_price − display_price` como margen | Esa diferencia es **posicionamiento** frente a la sugerencia del proveedor, no margen (metodología §3.1). El motor etapa 2 acepta `suggested_price` en la entrada pero **nunca lo lee** para computar. | El margen no sale solo de `C_acq` declarado por el operador (modo + coste unitario + fees de plataforma): también exige el precio mostrado (`display_price`), el cobro esperado, el flete, el manejo y el CAC del escenario. |
| Tomar `display_price` como coste de adquisición | `display_price` es el monto pagado en la puerta (`P`) y **ya incorpora** el incremento del plan de Dropi: contarlo otra vez duplica. La metodología advierte además que retro-derivar el coste desde el precio mostrado es aproximado (± redondeo). | Declara el coste unitario pagadero en `acquisition_unit_costs_cop` con `acquisition.mode = sale_price_payable`; deja que `display_price` actúe solo como `P`. |
| Escribir el porcentaje como «5», «0,05» o «50000» en un campo bps | Los bps son enteros 0–10.000: **5 % = 500 bps; 250 bps = 2,50 %** (§2, §3). | Convierte siempre: `% × 100 = bps` (5 % → 500; 3,29 % → 329). |
| Tratar stock desconocido como cero (o como disponible) | Desconocido y cero son estados distintos: el catálogo puede no traer stock. Además el stock no entra en la fórmula etapa 2. | Deja el desconocido como desconocido; un cero solo si la fuente dice cero. |
| Inferir un cero tarifario desde un `null` | `null` = sin dato. El motor marca `platform_fee_unknown` si falta cualquier fee, `acquisition_cost_unknown` si falta modo/coste, `logistics_cod_unknown`, `gateway_fee_unknown`, etc. Un fee genuinamente cero **debe declararse `0` en ambos campos** de plataforma. | Campo sin fuente = vacío/`null`. Cero solo con declaración expresa del propietario. |
| Pegar importes en centavos (Python) en el contrato WP | El WP usa **pesos enteros**; los contratos Python de experimentación usan **centavos**: copiar tal cual multiplica ×100 (§3). | Verifica la unidad del contrato destino antes de pegar cualquier importe. |
| Guardar la «propuesta inicial (hipótesis)» como coste confirmado | Mezcla dos tarifas públicas (COD 500 bps; gateway 329 + 800) con escenarios hipotéticos y deja el resto en `null`; por eso nace `provisional = true` y el panel avisa de no guardarla sin aprobación. | Úsala para **simular** (§4). Solo guarda como confirmado lo declarado grupo a grupo con su clase de procedencia y aprobación. |
| Suponer que el paquete por bodega se completa desde el default | `logistics.by_warehouse` **reemplaza el paquete entero** cuando la bodega coincide; los `null` internos quedan faltantes y el motor los marca. | Si declaras una bodega, declara su paquete completo o no la declares. |
| Meter el sobreflete en % (2 %) dentro de `insurance_cop` | `insurance_cop` es un valor **plano en COP**; el sobreflete publicado es un porcentaje del valor declarado y el contrato no tiene campo para él. | Úsalo para decidir valor declarado y registra el % como limitación/nota; no lo conviertas en silencio a un plano. |
| Meter el IVA de Mercado Pago dentro de `gateway.fixed_cop` (o darlo por incluido) | Las tarifas publicadas son «+ IVA» y el contrato no tiene campo de IVA: la propuesta carga el gateway **sin IVA** a propósito. | Declara 329/299/279 + 800 según velocidad y deja constancia de que va sin IVA; el tratamiento fiscal (IVA y retenciones) lo confirma el contador. |
| Promediar los tres escenarios en un «margen esperado» único | El motor no produce puntuación mezclada: reporta `conservative`/`base`/`favorable` lado a lado. La metodología §3.3/§3.2 exige sensibilidad sobre `r`, CAC, zona y `C_acq`, nunca una sola cifra de margen. | Lee los tres escenarios y decide con el rango completo a la vista. |
| Copiar un flete publicado de una zona como si fuera universal | El flete público varía por zona, peso/volumen y valor declarado; el contrato guarda un único `outbound_cop` por paquete. | Define la política (transportadora/servicio por bodega, zona y peso representativos, valor declarado) y declara ese valor etiquetado. |

---

## 7. Lista de cierre antes de guardar

- [ ] Cada valor tiene fuente real en los términos de §1 (ficha, acuerdo,
      página oficial/cuenta, tarifario o estimación interna propia).
- [ ] Unidades correctas: pesos COP enteros y bps (250 = 2,50 %; 500 = 5 %);
      sin centavos de Python ni flotantes (§3).
- [ ] Todo lo contractual sin acuerdo quedó en `null` (pendiente), no en `0`.
- [ ] Cada grupo con tarifa lleva su clase de procedencia; si es
      `verified_tariff`, con `source_ref` opaca y `captured_on` (§5.2).
- [ ] Simulaste primero (§4) y leíste población, aptos, rentabilidad
      calculada/datos insuficientes y capas simuladas.
- [ ] Si la configuración sigue siendo hipótesis, se guarda —si se guarda—
      como `provisional`, nunca como coste confirmado sin aprobación.

---

## Fuentes

Internas del repo:

- `wp-content/plugins/bakata-core/src/Intelligence/CommercialProfitability.php`
  — esquema `bakata-commercial-profitability-v1`, reglas de adquisición
  fail-closed, ponderación prepago/COD, escenarios y validación.
- `wp-content/plugins/bakata-core/src/Intelligence/CommercialCostDeclaration.php`
  — grupos, clases `verified_tariff`/`estimate`/`assumption`, catálogo de
  campos y `initialProposal()`.
- `docs/intelligence-cost-configuration-proposal-2026-12-16.md` — tarifas
  públicas verificadas, pendientes contractuales, JSON inicial propuesto y
  decisiones requeridas del operador (fecha de consulta: **2026-12-16**).
- `INTELLIGENCE-PRODUCT-SELECTION-METHODOLOGY.md` §3 — trampa de
  `display_price`, evidencia atribuida de costes (no tarifas de Bakatá) y
  sensibilidad.
- Panel Intelligence etapa 2 (`FunnelPanel.php`, `#bk-stage2`) — propuesta
  inicial sin guardar, simulación sin persistir y declaración estructurada
  con procedencia por grupo.

Oficiales citadas por la propuesta (consultadas el **2026-12-16**; las
tarifas cambian sin aviso: re-verificar antes de contratar):

- Dropi: página de soluciones para dropshippers (inscripción/mensualidad) y
  Términos §8.1 (comisión/condiciones por acuerdo o plan; **referencia no
  verificada con las fuentes del repo, a confirmar con el acuerdo**).
- Mercado Pago Colombia: página oficial de check-out y ayuda 33392
  (comisiones por velocidad de liquidación, «+ IVA»); contrastar en la
  cuenta.
- Interrapidísimo: Tarifario oficial v6 (vigente 2026-06-30) y T&C del
  Portal de Autogestión v6 (recaudo «Pago en Casa» 5 %, sobreflete, peso
  volumétrico, fletes por trayecto).
- Coordinadora, Servientrega y Envía: páginas oficiales de tarifas/servicios
  y preguntas frecuentes citadas en la propuesta, como contexto público
  hasta que el operador adopte una transportadora por acuerdo.
