# Solicitudes locales de investigación observada

Esta etapa crea un registro de intención, no un input BBA ni una cola ejecutable. WordPress guarda una solicitud por identidad, fecha y digest de la última observación elegible (stock positivo, precio presente, vigencia <=24h). El estado único es pending_integration. Capacidad global 10000, lock de MariaDB, POST capability+nonce, replay sin duplicados. No guarda tokens, notas, URLs ni datos de clientes. No existe dispatch, cron, AWS SDK, credencial, solicitud externa o transición a ejecución. Una nueva observación no reutiliza automáticamente una solicitud vieja. En una futura entrega deberá revalidarse vigencia y coincidencia del digest y construirse un snapshot de evidencia separado.

## Dependencias de integración
- BBA #177 y arquitectura actual: solo bakata-bba-run-v2 con filtro sintético; no cambiar ni disfrazar este modo. Coordinar el contrato versionado observado con el propietario BIF/BBA.
- Proveedor de evidencia: registro market_sources.py, revisar términos, robots, alcance, presupuesto y transporte autorizado. El agente Market actual no navega. No habilitar fuentes pendientes/bloqueadas.
- Entrega futura: identidad/digest de observación, referencias inmutables, procedencia y fecha, distinción entre faltantes y resultados vacíos, equivalencia no confirmada, límites de ejecución, recibo de entrega y deduplicación. Separar inputs/resultados reales de QA; aprobar IAM mínimo y costos. No usar el rol de WordPress para Bedrock directamente.
- El resultado de un agente es recomendación para revisión, no prueba de precio o demanda ni autorización de venta. Mantener evidencia manual existente separada de resultados automáticos.
- Siguiente: acordar contrato con #177, implementar consumidor y pruebas offline, validar piloto acotado autorizado antes de activar el botón de ejecución real.
