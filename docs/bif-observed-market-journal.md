# Investigación observada — journal durable local (fixtures)

Candidato offline. Se reutilizan `observed_market_batch.prepare` y
`observed_market.collect`; no se abre transporte, no se invoca AgentCore, no
se amplía el piloto de tres intentos ni se modifica WordPress o AWS.

El archivo SQLite privado (directorio 0700, archivo 0600, Linux) tiene
discriminador propio, esquema estricto, transacciones BEGIN IMMEDIATE,
synchronous FULL y triggers append-only. El operador inicializa un presupuesto
de vida explícito de 1..600 slots de adaptador para pruebas; no es cuota HTTP
ni autorización de gasto. Cada lote tiene un digest de plan y vínculos exactos
de observación, sin guardar payloads del catálogo. Antes de cualquier callback
se asignan todos los slots (máximo 60/lote). La asignación no se devuelve aunque
haya fallos o posiciones no intentadas. Una pareja request_id/fuente no puede
reasignarse ni cambiando el orden o presupuesto del lote.

Antes de cada callback se confirma una reserva durable, sin lease ni vencimiento.
El resultado y SHA-256 se guardan por separado en una transacción. Se conserva
la proyección normalizada, no respuesta cruda, excepción, secreto ni snippet.
Una respuesta válida vacía conserva su recibo. Al primer resultado no-ok se
detiene y cierra el lote; las posiciones posteriores quedan no intentadas.
Un fallo de persistencia o una interrupción deja un lote abierto no reconciliado:
el slot iniciado sin recibo se presenta como incierto, nunca como fracaso
seguro o llamada confirmada. La relectura valida digest del plan, recibos y
vínculos. El mismo lote retorna readback sin callbacks; un lote nuevo queda
bloqueado mientras exista uno abierto. No existe liberación, reparación,
reintento ni restauración automática. Un archivo perdido/restaurado no acredita
que las consultas no ocurrieron; se requiere custodia y reconciliación externa.

El alcance es un solo archivo local confiable, no una autoridad de ejecución
ni un mecanismo distribuido. Los hashes detectan inconsistencias, no autentican
la fuente ni protegen contra un administrador capaz de reescribir la base.
No hay integración CLI/productiva ni política de retención aprobada.
Los límites, términos de fuentes, presupuesto HTTP, separación de fixtures y
datos reales, recepción autenticada y reconciliación operacional deben
resolverse antes de conectar un consumidor en vivo.

Pruebas: registro y replay exacto tras reapertura, cuota y solapamientos,
error con evidencia previa, interrupción, fallo de escritura, inmutabilidad
y permisos del archivo. No llamadas reales.
