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

## Reconciliación explícita (esquema v2 de fixtures)

El operador obtiene `reconciliation_preview(batch_id)` y entrega su
`inspected_sha256` exacto a `reconcile_fixture` con referencia local del
operador, tiempo UTC y motivo enumerado. Se exige un bloqueo flock Linux
exclusivo no bloqueante del inode, compartido por todos los ejecutores de
esta versión. Mientras un callback esté activo, la reconciliación se rechaza.
El bloqueo es cooperativo, no una prueba distribuida de muerte del worker;
no se admite sustituir el archivo ni ejecutar procesos de otras versiones.
Los recibos confirmados permanecen idénticos; un inicio sin recibo recibe
estado unconfirmed y los no iniciados permanecen not-attempted. Cierre y
registro de reconciliación se escriben atómicamente. No se restituye presupuesto
ni se permite repetir ninguna pareja ya asignada. Se admiten lotes nuevos,
no solapados, dentro del cupo restante. No se entrega evidencia a WordPress.

El nuevo esquema es v2 y rechaza un archivo v1 sin modificarlo. Solo se han
previsto fixtures desechables; si existe un v1 que deba conservarse, se requiere
una migración offline revisada, nunca reinicializar para recuperar cupo.
