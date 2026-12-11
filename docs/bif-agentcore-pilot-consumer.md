# Piloto consumidor AgentCore

Consumidor CLI de una sola solicitud exacta, sin scheduler. Antes de invocar se verifica el snapshot vigente y se reserva un intento en MariaDB con llave única por solicitud, bajo lock global y máximo acumulado de tres reservas (incluidas inciertas). No se libera ni reintenta una reserva. El cierre CAS exige el identificador de intento, estado reservado y contadores válidos. Fallo de cierre conserva reserva. La ficha muestra estado y contadores, no contenido de búsqueda. No se modifica estado de intención ni se invoca BBA.

El consumidor Python recibe identidad y request ID, solicita snapshot y reserva vía WP CLI y llama a AgentCore una vez con SDK sin reintentos y región fija. Verifica cuenta AWS antes de reservar; el operador debe disponer de credencial específica de alcance mínimo y SDK compatible. No se provisiona ni se copia credencial a WordPress. La salida con referencias es transitoria e interactiva: no redirigir a logs o SSM con retención de contenido. No es una autorización de ejecución automática ni de venta. El siguiente paso operativo es revisar/provisionar identidad del worker, ejecutar un piloto autorizado y luego resolver retención de citas, BBA y entrega de resultados. El límite de tres es intencionalmente de vida del piloto, no cuota mensual de AWS. El buscador no confirma precios ni demanda.


El módulo del consumidor es `intelligence.agentcore_pilot_worker`. `intelligence.research_worker` conserva íntegro el coordinador de captura Dropify y sus contratos de seguridad.

## Inventario operativo de solicitudes (solo lectura)

El registro masivo no amplía el cupo de vida del piloto. El comando de preflight
de cola examina una página de hasta 20 identidades actualmente elegibles y
devuelve las solicitudes exactas sin intento previo, separando sin solicitud,
ya intentadas y cambios de observación. Se indica el cupo de vida restante
(incluye reservas, finalizadas e inciertas), incluso si está agotado.

Desde un checkout y proyecto Compose revisados, con actor autorizado:

```sh
printf '1' | docker compose run --rm --no-deps --pull never -T cli wp --user=ID_OPERADOR eval "$(tail -n +2 scripts/bif-observed-pilot-plan.php)"
```

La entrada es una página decimal 1..5000; repetir explícitamente para otras
páginas. Los recuentos de pendientes corresponden a la página, no al total
del catálogo. La selección no es una reserva ni un snapshot global; el
consumidor de una solicitud sigue revalidando y reservando bajo lock. No
imprimir contenido de productos ni resultados de búsqueda. El cupo 3 sigue
intacto, no se reinicia. Una autorización nueva y el transporte aprobado
son requisitos independientes de cualquier ejecución externa.

El validador compartido Python acepta ahora el payload histórico de nueve
campos y el v2 con el campo adicional supplier_store_id (decimal canónico,
1..10 dígitos, no cero). El hash del payload y request ID conservan su
vinculación exacta. La identidad local no cambia y el campo no concede
autorización, confirma variante ni prueba equivalencia.
