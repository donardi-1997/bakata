# ADR BCS-001: Meta WhatsApp Cloud API directa vs AWS End User Messaging Social

- Estado: aceptada (2026-12-09)
- Alcance: Bakatá Customer Service (BCS), Colombia, WooCommerce/WordPress.
- Evidencia de precios: `infra/bcs/rate-card.json`, `docs/bcs-cost-model.md`,
  `scripts/bcs_cost_model.py`.

## Contexto

BCS debe enviar y recibir mensajes de WhatsApp Business. Bakatá ya opera
WordPress + WooCommerce como fuente autorizada de catálogo y pedidos, con el
plugin `bakata-core` hospedado. No hay gasto AWS autorizado ni credenciales
Meta. El canal debe ser barato a baja escala, auditable y desacoplado.

## Opciones evaluadas

### A. Meta WhatsApp Cloud API directa

- Es la API oficial (`graph.facebook.com`); sin intermediario.
- Meta cobra solo por mensaje entregado: en Colombia (tarifas vigentes desde
  2026-10-01, USD) marketing `0.0094251687`, utility/authentication/service
  `0.0006049557`. Los mensajes entrantes no se cobran y hay 1.000 mensajes de
  servicio gratis por número y mes.
- Cloud API no tiene tarifa de plataforma: se paga únicamente a Meta.
- El webhook lo hospeda Bakatá (WordPress), con firma `X-Hub-Signature-256`
  validada antes de normalizar (ya implementado y probado con fixtures).

### B. AWS End User Messaging Social

- Cobra la tarifa Meta **más** una tarifa AWS: USD 0.005 por saliente y
  USD 0.001 por entrante. La tarifa Meta se factura con el rate card de India
  convertido a USD, por lo que puede diferir del listado USD directo.
- Ventajas: una sola factura AWS, IAM, métricas CloudWatch y soporte AWS.
- Desventajas: sobrecosto fijo por mensaje, dependencia de que AWS replique
  tarifas Meta, y no aporta capacidad que BCS necesite hoy: el webhook, la
  persistencia y la bandeja ya viven en WordPress/Control Bakatá.

## Comparación cuantitativa

Con el perfil conservador del modelo (6 entrantes, 3 service, 1 utility y 0.5
marketing por conversación):

| Conversaciones/mes | Total Meta directa | Total con AWS EUMS | Sobrecosto AWS |
|---:|---:|---:|---:|
| 100 | USD 0.8403 | USD 3.6903 | USD 2.8500 |
| 500 | USD 3.3040 | USD 17.5540 | USD 14.2500 |
| 1.000 | USD 6.9130 | USD 35.4130 | USD 28.5000 |
| 5.000 | USD 35.7848 | USD 178.2848 | USD 142.5000 |
| 10.000 | USD 71.8745 | USD 356.8745 | USD 285.0000 |

El sobrecosto de EUMS equivale a multiplicar por ~5 el costo del canal en este
perfil, sin beneficio funcional demostrable para BCS.

## Decisión

Usar **Meta WhatsApp Cloud API directa** como canal del MVP, con el adaptador
`CloudApi` existente y el webhook firmado en `bakata-core`. Mantener la interfaz
de proveedor para que un futuro adaptador AWS EUMS sea posible sin tocar el
motor conversacional.

## Consecuencias

- Bakatá asume el hosting del webhook (ya existente) y la validación de firma
  (implementada).
- Se requiere app Meta, WABA, número, token, app secret y dominio HTTPS público;
  hasta entonces `live_send=false` y todo se prueba con fixtures firmados.
- Las plantillas deben someterse a revisión de Meta.
- El modelo de costos queda parametrizado por rate card versionado: si Meta o
  AWS cambian tarifas, se actualiza el JSON y se regenera la tabla.

## Disparadores de revisión

1. AWS ofrece créditos o una arquitectura corporativa que exija EUMS.
2. EUMS incorpora una capacidad operativa necesaria (por ejemplo, opt-out
   gestionado) que Meta directa no ofrezca.
3. El volumen crece hasta que el sobrecosto AWS sea despreciable frente al
   valor de consolidar facturación y soporte.
