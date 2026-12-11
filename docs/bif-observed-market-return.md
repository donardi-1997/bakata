# Entrega autenticada de evidencia de mercado — fixture v1

Este incremento separa la entrega de evidencia del resultado económico y del
piloto AgentCore. El firmante Python lee un lote cerrado/reconciliado del journal
local y vuelve a validar la solicitud exacta. Proyecta hasta tres recibos por
producto, con referencias probables, importes observados en minor units,
moneda y disponibilidad literales, sin inferir demanda ni equivalencia. No
incluye payload original del catálogo, cuerpo HTTP ni snippets.

Envelope {payload, mac}: HMAC-SHA256 de los bytes UTF-8 exactos del payload,
precedidos por el dominio bakata-fixture-market-return-v1 y un byte NUL.
Clave dedicada de 32 bytes inyectada por el caller de pruebas; no reutilizar
clave económica. El receptor PHP de prueba verifica firma, forma, alcance,
fuentes/URLs, conteos, estados, tiempo (máximo 60 s desde emisión) y coincidencia
de los cinco campos de binding con el snapshot vigente de WordPress. Una
respuesta incierta o no intentada no puede traer referencias ni conteos.
El hash del recibo identifica la evidencia conservada en el journal, no prueba
por sí mismo autenticidad del comercio ni del transporte.

El receptor exige WP_CLI, BAKATA_CI_FIXTURES=1, host loopback y operador
manage_options. Se carga explícitamente en la prueba aislada; no se registra
endpoint, hook, importación, escritura, ni entrada visible de Intelligence.
La verificación es de solo lectura y puede repetirse. No existe aún ledger
de aceptación/deduplicación de paquetes, custodia aprobada de clave, ni
persistencia de evidencia en expedientes. Todos los flags de autorización
permanecen false; fixture_only=true. Ningún fixture debe migrarse a producción.
Antes de un importador real se requiere contrato distinto, política de
retención, transporte autorizado, firma con clave dedicada custodiada,
aceptación durable e idempotente y revisión de identidad/equivalencia.

Pruebas Python de firma desde el journal, paquete incorrecto y reconciliación;
pruebas PHP aisladas de autenticación, binding vigente, rechazo de scope,
caducidad y referencias inválidas. No se hacen llamadas a fuentes.
