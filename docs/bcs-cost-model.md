# BCS — Modelo de costos

Fecha: 2026-12-09. Moneda: USD (tarifas oficiales publicadas en USD). Región AWS:
`us-east-1`; mercado WhatsApp: Colombia (`CO`).

El cálculo es reproducible y auditable:

```powershell
python scripts/test_bcs_cost_model.py
python scripts/bcs_cost_model.py --format md
python scripts/bcs_cost_model.py --format json --volumes 100,500
```

Las tarifas viven en `infra/bcs/rate-card.json` (schema
`bakata-bcs-rate-card-v1`) con su fuente y fecha. Ningún precio se escribe a
mano en el código.

## Fuentes de tarifas

| Componente | Tarifa usada | Fuente |
|---|---|---|
| Meta WhatsApp Colombia | marketing 0.0094251687; utility/auth/service 0.0006049557 USD/mensaje entregado | Página oficial de precios de WhatsApp Business, vigente 2026-10-01 |
| Meta entrante | 0 USD | Igual |
| Meta servicio gratis | 1.000 mensajes service por número/mes | Igual |
| AWS End User Messaging Social | +0.005 USD/saliente, +0.001 USD/entrante | Página oficial de precios de AWS End User Messaging |
| Bedrock Nova Lite | 0.06 USD/Mtok entrada; 0.24 USD/Mtok salida | Página oficial de precios de Amazon Bedrock |
| Lambda | 0.20 USD/M solicitudes; 0.0000166667 USD/GB-s; free tier 1M + 400k GB-s | AWS Lambda Pricing |
| DynamoDB on-demand | 0.625 USD/M WRU; 0.125 USD/M RRU; 0.25 USD/GB-mes | DynamoDB Pricing |
| SQS | 0.40 USD/M solicitudes; 1M gratis | SQS Pricing |
| CloudWatch Logs | 0.50 USD/GB ingerido; alarma 0.10 USD/mes | CloudWatch Pricing |

Las tarifas marcadas `false` en `verified` deben confirmarse con la calculadora
AWS antes de cualquier gasto real. Las de mensajería Meta/AWS y Bedrock fueron
contrastadas contra la documentación oficial vigente.

## Supuestos por conversación (perfil por defecto)

| Supuesto | Valor |
|---|---:|
| Mensajes entrantes | 6 |
| Salientes service | 3 |
| Salientes utility | 1 |
| Salientes marketing | 0.5 |
| Llamadas a IA (solo 80% de conversaciones) | 0.8 |
| Tokens de entrada/salida por llamada | 900 / 160 |
| Invocaciones Lambda | 4 |
| GB-s por invocación | 0.05 |
| Escrituras/lecturas DynamoDB | 6 / 4 |
| Solicitudes SQS | 4 |
| Logs | 4 KB |

El perfil es conservador para atención comercial: mezcla servicio, notificaciones
de pedido y algo de marketing consentido. Se puede sobrescribir con
`--profile perfil.json` para simular otros escenarios.

## Resultado para 100 / 500 / 1.000 / 5.000 / 10.000 conversaciones

| Conversaciones/mes | Meta mensajería | AWS mensajería (EUMS) | Bedrock | Almacenamiento | Procesamiento | Observabilidad | Total Meta directa | Total con EUMS |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 100 | 0.5318 | 2.8500 | 0.0074 | 0.0010 | 0.0000 | 0.3002 | 0.8403 | 3.6903 |
| 500 | 2.9612 | 14.2500 | 0.0370 | 0.0049 | 0.0000 | 0.3010 | 3.3040 | 17.5540 |
| 1.000 | 6.5275 | 28.5000 | 0.0739 | 0.0097 | 0.0000 | 0.3019 | 6.9130 | 35.4130 |
| 5.000 | 35.0571 | 142.5000 | 0.3696 | 0.0486 | 0.0000 | 0.3095 | 35.7848 | 178.2848 |
| 10.000 | 70.7191 | 285.0000 | 0.7392 | 0.0971 | 0.0000 | 0.3191 | 71.8745 | 356.8745 |

Cifras en USD. `Procesamiento` es 0 por el free tier de Lambda/SQS a estas
escalas; deja de serlo en volúmenes mucho mayores.

## Lectura

- La mensajería Meta domina el costo (>85%). La IA opcional con Nova Lite es
  despreciable a estos volúmenes (~USD 0.00007 por conversación con IA), pero
  debe seguir acotada por presupuesto y fallback: un modelo caro o prompts
  enormes cambian el resultado.
- El plano serverless opcional casi no cuesta a estas escalas; el riesgo no es
  el precio sino la operación innecesaria. Por eso la IaC se entrega inactiva.
- AWS EUMS cuesta ~5x el canal directo en el perfil. Ver
  `docs/bcs-provider-decision.md`.
- No se incluye conversión COP: las tarifas oficiales se publican en USD. Si se
  requiere presupuesto en COP, se aplica la TRM del día como entrada explícita.

## Controles de gasto

- Desde 2026-12-23 no hay topes propios de mensajes: `monthly_budget_minor` y `daily_message_cap` valen 0 por
  defecto y 0 significa «sin tope». El gasto se sigue contando (`budget:month`). Si el operador elige un monto en
  Ajustes, el outbox se detiene al alcanzarlo.
- `AiBudget` reserva el peor caso en micro-USD antes de llamar a Bedrock y
  concilia con el uso medido; presupuesto 0 bloquea la IA.
- Circuit breaker por fallos y kill switch global.
- Alertas de salud por inbox muerto, outbox fallido/ambiguo y breaker abierto.
