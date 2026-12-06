# Lector de piloto live: contrato ejecutable por página (BIF-209)

Nueva ruta independiente del worker fixture, todavía sin despliegue.
`research_live_pilot.PilotLedger` admite una única autorización inmutable
(pilot-*, tienda exacta, páginas 1–3, expiración <=30min, source_ref SHA-256
de binding revisado). El ledger SQLite privado se inicializa una vez, no
se recrea ni libera ante incertidumbre. `run` reserva antes de llamar al
launcher inyectado, captura proyección, guarda bytes y hash, integra
BridgeArchive y registra avance. Pausa >=10 s, stop parcial/vacío o límite.
Recuperar solo evidencia guardada con archive_saved; no reenvío. Reabrir
un ledger reservado sin evidencia no autoriza otra consulta.

`live-catalog-bootstrap.php` es el MU loader de la imagen live, no de la
tienda. `live-catalog-page.php` es WP-CLI eval-file, argumentos no secretos
run/store/page/attempt. Comprueba ledger SQLite de solo lectura en ruta fija
/run/bakata-pilot/ledger.sqlite, estado/nonce/expiración; lee únicamente
la fila de credencial de la DB aislada, arma #212 y ejecuta el existente
dropify-capture-page.php. Gate revalida recibo SQL y ledger justo antes de HTTP.
No cliente HTTP alternativo. La imagen necesita extensión PHP SQLite3;
montar ledger actual en solo lectura, sin copiarlo ni sustituir inode, y
asegurar acceso mínimo al UID del worker (p.ej. grupo dedicado). No montar
volúmenes de producción ni DB comercial.

No hay aún un launcher de despliegue: se debe ligar la llamada a imagen y
contenedor exactos, DB independiente, credencial autorizada por canal
privado, aislamiento de red comprobado, egress exacto, TLS y watchdog.
No pasar un callback arbitrario como autorización real. El ledger local
es autoridad cooperativa del único host/controlador aprobado, no una
frontera distribuida: no inicializar otro ledger para eludir un bloqueo.
La llamada a run es API interna, no CLI live. CI usa proyecciones
sintéticas, nunca credenciales o consultas reales. No habilitar flags
fixture, timer o tienda. Compatibilidad PHP SQLite3 y WP-CLI completa
pendiente de prueba de imagen y launcher. source_ref no prueba por sí
mismo aprobación de credencial. No afirmar cobertura del proveedor.
