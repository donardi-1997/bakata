# BBA: rescate offline del contrato observado de #177

Base main `6132d53b350bfaf459d36a3df37e8c4bf2c5dee2`; fuente `c0508ae0b97c2a5c24bc980ebbc97ea811e161a9`. El candidato anterior mezclaba el contrato observado con la habilitación del handler Lambda y tenía pruebas que esperaban ejecutar agentes observados. Eso contradice #205, que mantiene el runtime sintético-only. La reconciliación preserva los archivos actuales de main y la historia del head anterior como padre del commit, sin reemplazar screening, orchestrator, input_loader, lambda_handler ni IAM.

- `observed_contract.py` extrae las validaciones de forma, límites, identidad, tiempos, paginación, screening no elegible y referencias de digest de #177. Devuelve únicamente un reporte de validación, no contexto BBA.
- La fixture original sigue marcada como sintética y no es evidencia comercial.
- La comprobación de pins VersionId/SHA-256 compara bytes y metadatos entregados offline. No hace GetObject, no acredita autenticidad del origen ni concede permisos. Referencias de digest internas se validan por formato, no contra un productor real.
- Regresiones: mutaciones, duplicados, campos faltantes, pins y rechazo por el normalizador operativo actual. El CI debe validar el nuevo SHA; el CI histórico de #177 no cubre esta reconciliación.
- Se difieren deliberadamente el adaptador observado operativo, toolboxes y proyecciones para agentes, Lambda y el loader conectado a S3. Sus cambios y pruebas históricas están en los commits 497fe0d, f8ffa18 y c0508ae. Los documentos antiguos siguen disponibles por SHA; el estado vigente no se sobrescribe. No se debe ejecutar el antiguo handler contra Bedrock.
- Falta acordar el contrato del productor BIF real, verificar provenance/bytes/receipts, cobertura y costos/demanda, y probar una ruta autorizada con guards compatibles. El schedule sigue fuera del alcance; no se activa Bedrock, IAM, QA o comercio.
