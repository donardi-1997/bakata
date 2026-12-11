# BIF — primera aceptación vertical observada

Corte de integración: 2026-12-08, main `70dc0f97`. Los diez PR de consolidación están integrados; esto no prueba su despliegue. BIF-01 y el censo de trece páginas tienen evidencia histórica de 130 identidades / 220 observaciones; no son un inventario vivo. No se ha autorizado una llamada nueva (página 14 o recurrente).

## Preflight de solo lectura

En un checkout revisado, desde la raíz y **solo tras confirmar el proyecto Compose y la versión de WordPress correctos**, un operador existente autorizado puede ejecutar:

```sh
docker compose run --rm --no-deps --pull never -T cli wp --user=ID_OPERADOR eval "$(tail -n +2 scripts/bif-observed-pilot-preflight.php)"
```

Sustituir ID_OPERADOR por el ID real autorizado. El script no inicia consultas a proveedores ni crea tablas, solicitudes o resultados. Reutiliza `VisibleCatalogPanel::observedOverview`, no otra política de triage. Devuelve únicamente agregados de la última observación y un estado: catálogo no inicializado, vacío, sin candidatos actuales o candidatos para revisión. Los motivos de retención se solapan; los estados de investigación pueden ser nulos. Un error de lectura no significa cero. El resultado no es un snapshot atómico con pasos posteriores ni certifica disponibilidad, precio o variante. No imprimir payloads de productos. CI usa exclusivamente MariaDB desechable, verifica rechazo sin actor y agregados de fixture.

## Orden de aceptación de un producto

| Gate | Evidencia exigida | Si no pasa |
|---|---|---|
| A0. Catálogo | Preflight actual, observación exacta, precio mostrado, stock positivo y edad <=24 h según triage existente | Retener; no convertir stock desconocido en positivo, no repetir capturas sin aprobación |
| A1. Investigación | Identidad + timestamp + digest, solicitud vigente, permiso de fuente/operador, intento disponible; respetar límite de vida del piloto | No despacho ni reintento de reserva incierta |
| A2. Mercado | Referencias actuales, variante y equivalencia revisadas, discrepancias y evidencia de demanda separada | No inferir demanda ni costos de anuncios |
| A3. Economía | Siete insumos declarados y evidencia, revisión actual, cálculo unitario y COD firmado; secreto dedicado, proyecto correcto, recuperación y aceptación operativa | No resultado comercial aprobado; mantener faltantes y revocación |
| A4. Selección | Evidencia completa y política/score revisados, identidad vinculada al contrato observado | No forzar score o elegibilidad |
| A5. Experimento | Readiness tienda/pagos/logística/privacidad, aprobación independiente de propuesta, presupuesto y pérdida máxima | No publicación ni gasto |
| A6. Aprendizaje | Cohorte conciliada de pedidos/entregas/recaudos/devoluciones y gasto real | No escalar por métricas incompletas |

El primer piloto no implica censo recurrente. El ledger económico ya fue validado con fixtures en #284, pero faltan aprovisionamiento/rotación de clave, recuperación de tres tablas y aceptación del transporte operativo. El productor BBA observado y las autorizaciones de fuentes siguen siendo gates independientes. Mantener todos los límites y estados sin autorización. 

## Preflight de un expediente exacto

Después de A0, seleccionar explícitamente una identidad y su fecha/digest actual desde el expediente privado, sin resolver por nombre o SKU. El operador pasa un objeto JSON privado por stdin (máximo 1024 bytes, solo identity, observed_at, observation_digest) al script:

```sh
docker compose run --rm --no-deps --pull never -T cli wp --user=ID_OPERADOR eval "$(tail -n +2 scripts/bif-observed-candidate-preflight.php)" < SELECCION_PRIVADA.json
```

Verificar previamente host/proyecto/release y custodiar la selección y salida localmente. No introducir secretos ni payloads de catálogo. Se reutilizan triage, contexto de solicitud, calidad de referencias y lectores de ledger. Expone estados y conteos, no precios, referencias, supuestos, contenidos de búsqueda ni cálculos monetarios. Identidad/timestamp/digest incorrectos, errores de lectura y actor no autorizado se rechazan. No crea ni reserva intentos, no indica cupo disponible, no verifica equivalencia/demanda ni habilita operaciones. Relectura de la observación al final, sin garantía de snapshot atómico o de vigencia posterior. La aceptación requiere revalidar cada gate y autorización al actuar. CI comprueba enlace exacto, rechazo de actor/selección, estados unitarios/COD y repetición de lectura en el MariaDB desechable existente.
