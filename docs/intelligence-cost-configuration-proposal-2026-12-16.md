# Bakatá Intelligence — propuesta de configuración inicial de costes

Fecha de consulta de fuentes: **2026-12-16**. Investigación de solo lectura; no se
contrataron servicios ni se consultaron datos privados. Esta propuesta **no** es
una declaración de costes confirmados: solo los valores marcados VERIFICABLE
tienen fuente pública, y los escenarios son HIPÓTESIS etiquetadas.

Estados: **VERIFICABLE HOY** (fuente oficial), **PENDIENTE CONTRACTUAL** (sin
tarifa pública; requiere acuerdo), **HIPÓTESIS** (supuesto de sensibilidad,
nunca coste confirmado), **DERIVADO** (aritmética propia sobre un dato
verificado).

## 1. Datos verificables hoy

| Parámetro | Unidad | Valor público | Fuente oficial (consultada 2026-12-16) |
|---|---|---|---|
| Dropi inscripción y mensualidad | COP | 0 (registro gratis, sin mensualidad) | dropi.co/soluciones-para-dropshippers |
| Interrapidísimo mensajería expresa, primer kilo | COP | Local 7.900 · Regional 11.600 · Nac. metropolitano 17.600 · Nac. municipal 20.000 · Difícil acceso 31.000 | Tarifario oficial v6 (vigente 2026-06-30), inter-portalweb-public-docs S3 |
| Interrapidísimo kilo adicional | COP | Según trayecto/distancia (3.800–22.000) | Tarifario v6 |
| Interrapidísimo recaudo «Pago en Casa» | % | **5%** del valor comercial (500 bps) | Tarifario v6, págs. 1 y 5; T&C Portal de Autogestión v6 |
| Interrapidísimo sobreflete valor declarado | % | 2% mensajería/carga exprés (1% carga terrestre) | Tarifario v6 |
| Interrapidísimo peso volumétrico | kg | alto×ancho×largo (cm) ÷ 6.000; se cobra el mayor, redondeando al kilo siguiente | Tarifario v6 |
| Coordinadora mensajería ≤5 kg | COP | 1–2 kg: Local 9.000 · Regional 10.450 · Nacional 17.830 · Zonal 25.750 · Otros 27.560 | coordinadora.com/envios/tarifas-e-informacion-general |
| Coordinadora manejo por valor declarado | % | 1% | Ibídem |
| Coordinadora COD | — | La página de tarifas no aplica a contra entrega; recaudo por acuerdo comercial | Ibídem; suite-logistica |
| Servientrega devolución | COP | No reclamado: doble flete. Causales del cliente: 100% del envío + 50% | servientrega.com (preguntas frecuentes) |
| Envía recaudo | COP | Hasta 2 SMMLV por envío | envia.co/servicios |
| Mercado Pago check-out | bps + COP | Dinero al instante **329 + 800 + IVA** · 7 días 299 + 800 + IVA · 14 días 279 + 800 + IVA; sin coste fijo mensual | mercadopago.com.co/herramientas-para-vender/check-out; ayuda 33392 |

## 2. Pendientes contractuales (sin dato público)

- **Dropi:** comisión por pedido (porcentaje y fijo según plan/acuerdo), coste unitario por SKU.
- **Recaudo COD:** componente fijo y tarifas de Servientrega, Coordinadora y Envía.
- **Seguro:** valor plano para la mayoría de transportadoras (el contrato solo admite `insurance_cop` plano).
- **Flete de devolución:** no publicado salvo condiciones de Servientrega.
- **Mercado Pago:** tasa de IVA aplicada por la pasarela (confirmar con contador).
- **Retenciones:** ReteFuente, IVA e ICA según régimen DIAN.

## 3. Configuración inicial propuesta

Solo con los valores públicos verificados; el resto queda pendiente (null), que
el motor ya interpreta como «sin dato», nunca cero. Validada contra
`CommercialProfitability::validateConfig()`.

```json
{
  "schema": "bakata-commercial-profitability-v1",
  "config_version": "profitability-0.1.0",
  "acquisition": {"mode": "unknown", "platform_fee_pct_bps": null, "platform_fee_fixed_cop": null},
  "acquisition_unit_costs_cop": {},
  "logistics": {
    "default": {"outbound_cop": null, "return_freight_cop": null, "cod_fixed_cop": null, "cod_pct_bps": 500, "insurance_cop": null},
    "by_warehouse": {}
  },
  "handling": {"packaging_cop": null, "handling_cop": null},
  "scenarios": {
    "conservative": {"refusal_bps": 3000, "return_bps": null, "cac_cop_per_dispatched": 30000, "recovery_pct_bps": null},
    "base": {"refusal_bps": 2200, "return_bps": null, "cac_cop_per_dispatched": 25000, "recovery_pct_bps": null},
    "favorable": {"refusal_bps": 1500, "return_bps": null, "cac_cop_per_dispatched": 20000, "recovery_pct_bps": null}
  },
  "prepaid_mix_bps": null,
  "gateway": {"pct_bps": 329, "fixed_cop": 800},
  "provisional": true
}
```

Notas: `cod_pct_bps=500` corresponde a Interrapidísimo como transportadora
asumida; `gateway` es Mercado Pago al instante **sin IVA** (no representable en
el contrato); `outbound_cop` queda pendiente porque depende de zona y peso.

## 4. Escenarios (HIPÓTESIS, no costes)

| Escenario | `refusal_bps` | Ancla | `cac_cop_per_dispatched` | Ancla |
|---|---|---|---|---|
| Conservador | 3000 (30%) | Extremo superior de la convergencia Colombia 15–30% (metodología §3.2) | 30.000 | Extremo superior del único claim operador CO (20.000–30.000, Tier 2) |
| Base | 2200 (22%) | Dentro del rango; canal Dropi 20–22% vía WhatsApp | 25.000 | Punto medio del claim |
| Favorable | 1500 (15%) | Extremo inferior de la convergencia | 20.000 | Extremo inferior del claim |

`return_bps` y `recovery_pct_bps` quedan nulos: la metodología no aporta ancla.
Ningún escenario es un margen esperado ni una aprobación de precio.

## 5. Decisiones requeridas del operador

1. Transportadora y servicio por bodega (el contrato no tiene esa dimensión).
2. Política de zona y peso para `outbound_cop` (7.900 / 11.600 / 17.600 / 20.000).
3. Valor declarado (fija el 2% de sobreflete y la responsabilidad).
4. Condiciones COD negociadas por transportadora.
5. Política de devoluciones (quién paga el retorno).
6. Comisión exacta de Dropi y coste unitario por SKU.
7. Velocidad de liquidación de Mercado Pago y tratamiento del IVA.
8. Mezcla de prepago real de Bakatá.
9. Aprobar (o corregir) la línea base de escenarios y cuándo se sustituye por medición.
10. Decidir si se extiende el contrato para IVA, seguro porcentual, tarifa por zona, transportadora o retenciones.

## 6. Límites

- Las tarifas cambian sin aviso: re-verificar antes de contratar.
- No se usó ninguna estimación como si fuera tarifa.
- Sin costes confirmados, el motor seguirá devolviendo `insufficient_cost_data`:
  ese es el comportamiento correcto y esperado.
