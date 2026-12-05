# BIF-11B.2 — Persistencia del intento de revisión en CI

BIF-11B.1 pasó cinco workflows en e40edda. Este bloque pendiente de CI.
Reutiliza el mismo paso Foundation y el mismo fixture de censo/experimento.
Python mantiene abierta la base temporal del embudo, genera desafío de 256
bits ligado a run, candidato, digest, cabeza y principal WP esperado, ejecuta
WP-CLI aislado con timeout de 180s y recoge exactamente un recibo del stdout
del proceso hijo. El recibo se emite después de pasar las pruebas WP.
No se expone endpoint ni clave, no se requiere manipular JSON manualmente.

persist_fixture_intent valida forma exacta, contexto, identidad declarada por
el hijo confiable y ausencia de autoridades; record recalcula la propuesta y
realiza CAS bajo transacción. Evento determinista por desafío, actor fixture-wp-ID,
motivo contiene digest del recibo. Se reabre SQLite y verifica persistencia,
estado y rechazo de replay. El recibo completo no se persiste; el digest
vincula su contenido, no es firma. No aceptar esta función como endpoint ni
usar datos procedentes de navegador, agente o red. El proceso y ambiente CI
son la frontera de confianza, no autenticación criptográfica o humana.
El registro sigue marcando actor_authenticated false y todas las autoridades
false. El producto positivo de WooCommerce usa decisión independiente.

Pruebas adicionales de replay, alteración y gate CI. Pendientes sesión HTTP
real, autorización humana independiente, evidencia observada, persistencia
de decisión comercial real y segregación de cuentas de agentes.
No modifica DecisionLedger ni importadores. No habilita producción,
scheduler, AWS, campañas, compras ni gasto. BIF-12 puede avanzar offline.
