# BIF-11A — Historial de revisión de propuestas sintéticas

BIF-10B pasó los cinco workflows en fd4d0bb. BIF-11A: código offline, CI pendiente.

FixtureReviewLedger es una base SQLite privada separada de FunnelLedger y
DecisionLedger. Directorio privado, archivo 0600, schema/application_id
validados, FULL synchronous, BEGIN IMMEDIATE, append-only con triggers.
Límites: 2048 eventos, 64 por candidato, 32 MiB, 8 KiB por evento.
No borrar automáticamente. Hash encadenado por identidad sintética; no firma
ni autenticación frente a un administrador del filesystem.

El operador de fixture llama a preview(funnel, run_id, candidate, assumptions,
budget=..., now=...). record recalcula el preview BIF-10A desde el terminal
inmutable, comprueba digest esperado y cabeza anterior dentro de transacción,
referencias fixture de actor/motivo/evento y cronología. No acepta JSON del
cliente, ni acciones de DecisionLedger. Solo accept-for-fixture-review si
hay borrador inerte, campaña scenario-review-ready y presupuesto hipotético
respetado; reject/defer no requieren rentabilidad. revoke retira aceptación
previa aun si el snapshot caducó, usando CAS y referencia al evento anterior.
Un nuevo run, supuestos/presupuesto distintos o snapshot vencido exige nueva
revisión. status no convierte una revisión de fixture en autorización.

actor_authenticated siempre false: no hay identidad humana autenticada,
sesión web, endpoint ni aprobación comercial. No se escribe DecisionLedger
ni se modifica ApprovedDraftSandbox. BIF-11B exige integración de identidad
y autorización independiente sobre evidencia observada y revisada; no promover
fixtures a datos reales. Todas las autoridades de gasto/ejecución/Woo false.
Siete pruebas cubren persistencia, CAS, replay, cambios de propuesta,
caducidad, revocación, rechazo, defer, roles declarados e inmutabilidad.
Sin workflows adicionales, AWS, despliegues, publicación o gasto.
