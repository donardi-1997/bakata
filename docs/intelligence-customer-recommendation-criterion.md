# Criterio versionado de recomendación para Customer Service

Fecha: 2026-12-09. Versión: `customer-recommendation-criterion-v1`.
Estado: implementado en el mecanismo; la política sigue **no aprobada**.

## Criterio v1

Un producto solo puede presentarse al cliente como recomendación si cumple
**todo** lo siguiente:

- Está publicado.
- Está comercialmente autorizado.
- Tiene precio, stock y disponibilidad verificados.
- Tiene evidencia vigente de rentabilidad y de logística.
- Su acción, margen, riesgo y antigüedad cumplen la política aprobada.

No se permite:

- Presentar un ranking observado como recomendación autorizada.
- Recomendar con datos insuficientes: en ese caso se abstiene.
- Usar el score de candidato comercial como consentimiento del cliente.

## Contrato del mecanismo

Clase: `RecommendationAuthorization` (`bakata-recommendation-policy-v2`).
Opción WordPress: `bakata_recommendation_policy_v1` (JSON canónico).

Política por defecto, **sin aprobar**:

```json
{"allowed_actions":[],"allowed_risk_flags":[],"approval_ref":null,
 "approved":false,"criterion_version":"customer-recommendation-criterion-v1",
 "max_age_seconds":null,"min_margin_bps":null,
 "schema":"bakata-recommendation-policy-v2","valid_until":null}
```

Una política aprobada debe fijar `approval_ref`, `valid_until`,
`allowed_actions`, `min_margin_bps`, `allowed_risk_flags` y
`max_age_seconds` (máximo 7 días).

Fila de recomendación (`ROW_FIELDS`): `product_ref`, `action`, `margin_bps`,
`risk_flags`, `as_of`, `evidence_as_of`, `published`,
`commercially_authorized`, `price_verified`, `stock_verified`,
`availability_verified`, `profitability_evidence_ref`,
`logistics_evidence_ref`, `evidence_refs`.

Razones posibles: `policy-missing`, `policy-invalid`, `policy-unapproved`,
`policy-expired`, `recommendation-invalid`, `not-published`,
`not-commercially-authorized`, `price-unverified`, `stock-unverified`,
`availability-unverified`, `evidence-future`, `evidence-stale`,
`action-not-allowed`, `margin-below-policy`, `risk-flag-not-allowed`,
`recommendation-stale`, `recommendation-future`.

## Integración con A5

- A5 consume `CustomerServiceCatalogReader::recommendations()`.
- La salida solo contiene filas autorizadas; el estado es
  `awaiting-authorization-criterion`, `authorized-for-read` o
  `no-authorized-recommendations`.
- A5 no recibe rankings observados ni candidatos bloqueados.
- Cambiar el criterio exige una nueva versión, pruebas y coordinación con A5.

## Estado de datos (130 identidades recuperadas)

Con el catálogo recuperado no hay ningún producto recomendable: el stock es
desconocido en 130/130 y faltan precio de venta y costos revisados. La
shortlist inicial queda vacía por abstención, no por falta de productos.

## Pruebas

`scripts/test-visible-catalog-panel.php` cubre política ausente, no aprobada y
vencida; fila válida; y rechazo por falta de publicación, autorización
comercial, precio, stock o disponibilidad verificados, evidencia vencida o
futura, acción no permitida, margen insuficiente, riesgo no permitido y
antigüedad.
