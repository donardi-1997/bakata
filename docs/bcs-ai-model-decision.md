# ADR BCS-002: modelo de IA por defecto y alternativas

- Estado: aceptada para el MVP (2026-12-09), sujeta a medición en piloto.
- Alcance: proveedor opcional Amazon Bedrock (Converse API).
- Evidencia de precios: `infra/bcs/rate-card.json`; tarifas oficiales us-east-1.

## Contexto

BCS usa IA solo para interpretar lenguaje natural y redactar respuestas
fundamentadas. Las operaciones comerciales son deterministas y la IA nunca es
obligatoria. El modelo debe ser barato, disponible en la región, con contexto
suficiente para un historial acotado y capaz de responder en español con
instrucciones estrictas.

## Alternativas (USD por 1M tokens, on-demand, us-east-1)

| Modelo | Entrada | Salida | Contexto | Modalidad | Fuente |
|---|---:|---:|---:|---|---|
| Amazon Nova Micro | 0.035 | 0.14 | 128K | Texto | AWS Price List |
| **Amazon Nova Lite** | **0.06** | **0.24** | 300K | Texto, imagen, video | AWS Price List |
| Claude Haiku 5.5 | 0.11 | 0.55 | n/d | Texto | AWS Price List |
| Claude Haiku 4.5 | 1.10 | 5.50 | 200K | Texto, imagen | AWS Price List |

Los precios varían por región y por modo de inferencia (batch, cross-region,
priority); la tabla es la tarifa on-demand regional de referencia.

## Decisión

**Nova Lite como valor por defecto configurable.** Razones:

1. Costo bajo: con 900 tokens de entrada y 160 de salida por llamada cuesta
   ~USD 0.00009; 1.000 llamadas/mes ≈ USD 0.09.
2. Contexto de 300K y multimodalidad permiten reutilizarlo si se habilita
   multimedia opcional, sin cambiar de proveedor.
3. Disponible en la región de referencia y ya usado por BBA en el repositorio.
4. Es un valor por defecto, no un bloqueo: `bedrock_model_id` es configurable
   con allowlist y cada modelo tiene precio explícito para el presupuesto.

Nova Micro es la alternativa de mínimo costo para texto puro; Claude Haiku 5.5
es la alternativa de mayor calidad a ~1.8x el costo de Nova Lite; Haiku 4.5
solo se justificaría con evidencia de calidad que compense ~18x.

## Benchmark económico reproducible

`scripts/bcs_bedrock_bench.py` calcula el costo por llamada con el rate card
versionado para una carga estándar (900 tokens de entrada, 160 de salida):

| Modelo | USD/llamada | USD/1.000 llamadas |
|---|---:|---:|
| amazon.nova-micro-v1:0 | 0.00005390 | 0.053900 |
| amazon.nova-lite-v1:0 | 0.00009240 | 0.092400 |
| anthropic.claude-haiku-5-5 | 0.00018700 | 0.187000 |
| anthropic.claude-haiku-4-5 | 0.00187000 | 1.870000 |

Latencia y calidad se reportan como **no medidas**: sin credenciales ni
autorización de gasto no se hacen llamadas reales. `--live` se rechaza
explícitamente. Pruebas: `scripts/test_bcs_bedrock_bench.py`.

## Consecuencias

- La calidad y la latencia no se afirman sin medición: el piloto debe comparar
  respuestas contra el motor determinista y registrar latencia/costo por
  llamada (`usage` en la respuesta Bedrock).
- Cualquier cambio de modelo exige actualizar el rate card, el presupuesto y
  el vector de pruebas.
- Si Bedrock falla, no hay presupuesto o el modelo no está permitido, BCS
  responde con reglas y audita el fallback.
