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

## Recepción durable aislada (siguiente incremento)

`ObservedMarketFixtureReceipt` guarda únicamente la proyección verificada en
una tabla distinta, `bakata_fixture_market_receipt`, exclusiva del WordPress
desechable de CI. No hay hook, endpoint, UI ni incorporación al ledger de
referencias manuales, ni cambio en la cuota AgentCore. Se conservan el hash
del primer payload firmado y el hash de la proyección estable. Un máximo de
600 solicitudes, una fila inmutable por request_id; no es un límite operativo.
La reemisión fresca del mismo contenido (incluso con otra fecha de emisión)
retorna replay y conserva el primer recibo. Cualquier cambio de lote,
referencias o estados para la misma solicitud se rechaza, incluso si no
solapa fuentes; esta restricción conservadora se revisará en un contrato real.
La firma, actor, ventana temporal y observación se verifican incluso en
replays. La lectura por request_id revalida integridad y clasifica como
current-fixture o historical-fixture según snapshot vigente. No equivale a
prueba del mercado ni autoriza persistencia comercial. No hay migración de
fixtures a producción. Un fallo posterior a la escritura se reconcilia por
lectura, no asumiendo fracaso; un cambio de observación concurrente puede
dejar una fila histórica, nunca evidencia heredada por la nueva captura.
La tabla no protege contra un administrador que pueda reescribir payload y
hash; no se revalida el MAC histórico con una clave retenida.

El workflow Dropify visible catalog panel exporta un snapshot exacto pendiente
del WordPress desechable, lo usa en el journal Python con respuesta vacía
sintética, firma con clave efímera de CI, y verifica/acepta/relee el paquete
en PHP. Los tests de persistencia ejercitan además referencia no vacía,
retransmisión, conflicto, caducidad, corrupción y acceso no autorizado.

## Presentación del expediente y separación de fixtures

El expediente conserva sus secciones y referencias manuales. Añade un ancla
"Investigación de mercado" dentro del mismo expediente (sin menú nuevo). En
la vista normal solo indica que la integración operativa no está habilitada;
no carga la clase ni lee la tabla de recibos de CI. Se conservan sin cambios
los indicadores, la prioridad, la equivalencia, los cálculos y las decisiones.
La vista previa CLI `ObservedMarketFixtureReceipt::preview` obtiene el recibo
exacto por request_id y usa el mismo bloque de presentación bajo el gate
fixtureOperator. Los resultados sintéticos se rotulan como SOLO PRUEBAS y
no son enlaces externos: títulos y URLs se escapan como texto, precio COP
usa 100 unidades menores por peso, moneda/desconocido no se inventa.
Se distinguen recibos vigentes e históricos, respuesta vacía, bloqueo, error,
incertidumbre y no intento. No se suman a referencias reales ni se incorporan
al grounding. Las pruebas PHP verifican datos del recibo persistido,
escape de títulos, historial y actor; Playwright verifica el estado
deshabilitado y la navegación del expediente en móvil. No se registra ruta
CLI nueva ni pantalla productiva de resultados. La admisión comercial y la
integración real de evidencia quedan pendientes.

## Consumidor de extremo a extremo (solo fixtures)

El módulo `observed_market_consumer` separa collect_fixture y deliver_fixture.
La colección reutiliza el journal existente y nunca entrega implícitamente.
La entrega exige lote cerrado, selección completa en orden original y cinco
campos exactos por solicitud. Valida y firma todos los paquetes antes del
primer callback receptor. Lee primero el recibo exacto: si coincide con la
proyección esperada, no escribe; si es histórico, distinto o ilegible,
detiene la entrega. Solo cuando no existe recibo invoca accept una vez y
exige relectura coincidente. Una excepción, confirmación ausente o estado
inesperado después del intento queda write-unconfirmed; no se reintenta ni
se procesa la siguiente solicitud. Un lote detenido por la colección
conserva sus estados (incluidos no intentados); entrega completa no significa
investigación exitosa. No se imprimen payloads ni mensajes de excepción en
el resumen.

Una nueva invocación explícita de entrega relee el receptor antes de decidir
si escribe, sin relanzar colección. Ausencia de recibo no prueba ausencia
de escritura; el receptor idempotente limita duplicados, pero no hay lock
distribuido ni ledger durable separado de intentos de entrega. No ejecutar
consumidores concurrentes ni convertirlo en un retry programado. El reloj
es explícito de prueba, no autorización operativa. CI ejecuta el consumidor
con una solicitud exportada de WordPress desechable, una respuesta vacía
sintética y clave efímera, verifica recepción y que una segunda entrega
no vuelve a escribir ni consultar. Los tests unitarios cubren dos solicitudes,
ack perdido, conflicto, readback ausente, interrupción y selección incorrecta.
No se añade scheduler, transporte HTTP, clave real ni importador comercial.
