# BIF-07B — Ledger persistente del embudo sintético

Estado: código offline; CI por verificar. BIF-07A aprobado en 2fe81a5 (5 workflows).

FunnelLedger es una base SQLite privada independiente de LocalHistory, JobQueue
y los almacenes comerciales. Inicialización explícita, archivo 0600, directorio
privado, schema/application_id verificados, synchronous FULL, transacciones
BEGIN IMMEDIATE, límite de 64 ejecuciones / 256 MiB, sin limpieza automática.
Máximo 4 MiB de entrada y 1 MiB de reporte por ejecución. No usar datos reales,
PII, credenciales, WordPress ni montajes públicos. La identidad de ejecución es
SHA-256 del plan y entradas canónicas tipadas; repetición idéntica devuelve el
mismo ID, cualquier cambio de evidencia produce otro ID. Los inputs y los
resultados terminales son inmutables por triggers; no son firmas ni protección
frente a un administrador del filesystem.

Flujo programático, sin archivos JSON manuales:

    ledger = FunnelLedger.initialize(private_path)
    run_id = ledger.register(frozen, searches, costs, now=epoch)
    lease = ledger.claim(run_id, now=epoch)
    ledger.step(lease, now=epoch)  # researched
    ledger.step(lease, now=epoch)  # completed
    report = ledger.result(run_id)

Para reiniciar, abrir FunnelLedger(private_path), consultar status y reclamar
solo si no hay lease vigente. Cada claim aumenta generation (fencing), token
aleatorio y plazo de 1..900 s (300 por defecto). Los cambios de checkpoint
usan CAS en transacción, con estado, token, generation, plazo y etapa. Máximo
3 claims; un fallo explícito libera el lease conservando checkpoint; al agotar
el presupuesto queda exhausted. Un crash no necesita repetir captura: se
reconstruyen plan y fixtures persistidos y se recomputa únicamente trabajo puro.
El checkpoint researched conserva digest agregado de reportes de mercado.
El resultado se verifica recalculando el pipeline; no se aceptan reportes de
terceros. El tiempo UTC explícito proviene de un operador local confiable;
no es un coordinador distribuido ni un reloj de seguridad. No hay renovación
de leases, scheduler, polling automático ni efectos comerciales.

Ocho tests: replay y reapertura, exclusión y fencing, expiración, reintentos,
fallo explícito, entradas y tiempos inválidos, inmutabilidad, corrupción de
checkpoint, límites/privacidad (algunos tests cubren varios casos).
Ejecutar PYTHONPATH=services/intelligence python3 -m unittest discover -s services/intelligence/tests -p 'test_bif*.py' -v

Pendiente: aceptación CI, pruebas de interrupción a nivel proceso y
concurrencia real, retención/exportación autorizada, BIF-08 adaptadores y
BIF-09 vista privada. No habilita BIF-02B/03B/05B/06B ni gasto, red, timers,
AWS, campañas o productos. No modificar JobQueue ni los contratos BBA.
