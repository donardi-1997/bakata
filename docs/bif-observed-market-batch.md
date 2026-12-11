# BIF — núcleo determinista de investigación por lotes

Estado: candidato offline, sin ejecución real ni habilitación de fuentes.

Se reutiliza `observed_market.collect` por cada pareja observación/fuente; no
hay un segundo normalizador ni un nuevo ejecutor de producción. `prepare`
valida todas las observaciones v1/v2 exactas, identidad única, vigencia, query,
fuentes registradas con adaptador de búsqueda y presupuesto explícito antes de
invocar el callback. Máximo 20 observaciones, tres fuentes y 60 llamadas al
adaptador; respetar también el límite de consultas por fuente. Estas cifras son
límites técnicos de prueba, no autorización, costo estimado ni cuota del proveedor.

`run` procesa secuencialmente el lote y carga cada slot antes de llamar al
colector. Conserva recibos válidos en memoria, incluidos resultados vacíos.
El primer blocked/http_error/unparseable o resultado sin confirmar detiene
todo el lote; las posiciones restantes se distinguen como not-attempted.
No reintenta, no usa fallback, no confunde una respuesta vacía con un fallo.
Cada resultado mantiene identidad, request ID, fecha y digest; las coincidencias
probables siguen sin confirmar equivalencia. No infiere demanda, costo ni ventas.

El presupuesto cuenta invocaciones al adaptador, no peticiones HTTP reales:
robots.txt, transporte y límites de red requieren controles independientes.
No se construye cliente HTTP ni AWS, no se invoca modelo, no se añade CLI,
scheduler, reserva durable, persistencia ni integración con el ledger de tres
intentos AgentCore. Las pruebas inyectan respuestas sintéticas. No usar esta
función como autorización ni mecanismo de reejecución en vivo. Los estados
técnicos de fuentes no acreditan términos de uso ni permiso de extracción.
Antes de conectar el consumidor: revisar permisos de fuentes y retención,
egreso, presupuesto HTTP y plazo, reserva durable por trabajo, revalidación
de observación antes de adquisición, persistencia atómica de recibos y
reconciliación de resultados inciertos. Mantener separado el piloto AgentCore.

Pruebas: `test_observed_market_batch.py` en la suite Intelligence existente,
incluidas selección inválida previa a cualquier llamada, resultado vacío,
parada por bloqueo/error, excepción incierta y recibos vinculados.
