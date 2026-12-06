# Piloto consumidor AgentCore

Consumidor CLI de una sola solicitud exacta, sin scheduler. Antes de invocar se verifica el snapshot vigente y se reserva un intento en MariaDB con llave única por solicitud, bajo lock global y máximo acumulado de tres reservas (incluidas inciertas). No se libera ni reintenta una reserva. El cierre CAS exige el identificador de intento, estado reservado y contadores válidos. Fallo de cierre conserva reserva. La ficha muestra estado y contadores, no contenido de búsqueda. No se modifica estado de intención ni se invoca BBA.

El consumidor Python recibe identidad y request ID, solicita snapshot y reserva vía WP CLI y llama a AgentCore una vez con SDK sin reintentos y región fija. Verifica cuenta AWS antes de reservar; el operador debe disponer de credencial específica de alcance mínimo y SDK compatible. No se provisiona ni se copia credencial a WordPress. La salida con referencias es transitoria e interactiva: no redirigir a logs o SSM con retención de contenido. No es una autorización de ejecución automática ni de venta. El siguiente paso operativo es revisar/provisionar identidad del worker, ejecutar un piloto autorizado y luego resolver retención de citas, BBA y entrega de resultados. El límite de tres es intencionalmente de vida del piloto, no cuota mensual de AWS. El buscador no confirma precios ni demanda.


El módulo del consumidor es `intelligence.agentcore_pilot_worker`. `intelligence.research_worker` conserva íntegro el coordinador de captura Dropify y sus contratos de seguridad.
