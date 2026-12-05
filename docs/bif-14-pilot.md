# BIF-14A — Piloto integral sintético de aceptación

BIF-13B pasó los cinco workflows en 0c9443f. BIF-14A pendiente CI.

test_bif_pilot.py integra las APIs existentes, sin red ni nuevos workflows.
Diez páginas de 10 filas, censo cerrado por límite, 100 IDs únicos. No
afirma cobertura del proveedor. Importación idempotente, cuatro páginas
de lectura, shortlist global 20, cinco respuestas de mercado favorables
y 15 bloqueadas. Se verifica reanudación de checkpoint y fencing de lease,
proyección administrativa atómica y preservación de vista ante caducidad.

Cinco propuestas hipotéticas con costos explícitos y escenarios, score
fixture explícito (no observado), selección de tres por política de lote.
Tres reservas y una repetición no solapada de un producto, con revisión
fixture independiente de cada baseline. Presupuesto hipotético 250000
minor units COP de gasto directo y 1250000 de pérdida máxima. No representa
capital real. Cuatro registros acumulan 200000/1000000 de reserva. Reloj
simulado avanza 23 días; se concilian dos resultados del mismo producto
y un tercero con sobrecosto. Cuarto permanece pendiente. Verifica aprendizaje
solo tras dos resultados, beneficio simulado 480000 minor units COP,
incidente, gasto consumido 1000000, pérdida 610000, reserva pendiente 50000,
replay rechazado y reapertura persistente. Sin score/política actualizados.

La frontera WP-CLI BIF-10B/11B.2 y conciliación MKT BIF-12B siguen en
sus pruebas aisladas existentes; no se simula que son parte de esta
misma cohorte. No BBA/Bedrock, BAA observada, WooCommerce real, compra,
gasto, proveedor externo, scheduler o despliegue. No autoriza un piloto
observado. Los caps de concentración son de propuesta, no restricciones
persistidas del ledger. El bloqueo de nuevas reservas tras incidente se
prueba por el motor de presupuesto existente; este piloto verifica estado.
Pendiente CI y consolidación BIF-14B: evidencia de aceptación, integración
con #158, gates observados y plan de activación explícito.
