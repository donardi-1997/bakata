# BCS ↔ Control Bakatá — contrato de proyección v1

Estado: implementado el productor y el contrato; el consumidor (Control) se
coordina con el Agente 1. No se crea un segundo sistema de administración.

- Esquema: `services/contracts/bcs/control-projection-v1.schema.json`
  (JSON Schema draft 2020-12, `$id` versionado).
- Productor: `Bakata\Core\WhatsApp\ControlProjection` (`Control.php`).
- Persistencia MVP: opción de WordPress `bakata_bcs_control_projection`
  (autoload `false`) y export JSON por `ControlProjection::export()`.
- Consumidor: Control Bakatá. La lectura usa el adaptador existente hacia
  WordPress; **no se agrega un endpoint público nuevo**. Cualquier endpoint
  autenticado futuro requiere contrato y revisión de seguridad conjunta.
- Lector de referencia del consumidor: `scripts/bcs_control_ingest.py`
  (valida esquema, rechaza PII, detecta proyección obsoleta y resume estado).
  Control puede adoptarlo sin redefinir la lectura. Pruebas:
  `scripts/test_bcs_control_ingest.py`.

## Garantías

1. Solo agregados: nunca teléfonos, BSUID, nombres, correos, direcciones,
   cuerpos de mensaje ni identificadores de pedido.
2. `privacy.aggregate_only=true` y `privacy.contains_pii=false` son constantes
   del esquema.
3. El productor valida el documento contra el esquema y ejecuta un escáner de
   PII antes de publicar; si falla, lanza `DomainException` y no publica.
4. `activation` reporta las banderas reales (envío, campañas, escrituras,
   IA externa, kill switch, configuración Meta/webhook) sin inferir éxito.
5. `health` distingue inbox muerto, outbox fallido, outbox ambiguo, breaker
   abierto y contactos bloqueados por intentos de identidad.
6. `commerce.profitability_minor` es siempre `null` hasta incorporar COGS,
   reembolsos, comisiones y publicidad; `unknown_inputs` los enumera.
7. Si una fuente falla, el documento no se fabrica con ceros falsos: el
   productor lanza y Control debe mostrar "no disponible".

## Campos

| Grupo | Contenido |
|---|---|
| `schema`, `generated_at`, `period` | Identidad de versión y ventana del reporte |
| `activation` | Banderas efectivas; `ai_provider` y estado de configuración |
| `health` | Estado operativo agregado |
| `conversations` | Totales por estado/modo, asignadas y handoffs |
| `messages` | Registrados, entrada/salida y estados de entrega |
| `quality` | Latencia media de respuesta, tipos no soportados, inyecciones bloqueadas, fallbacks de IA |
| `commerce` | Conversiones, ingresos, recuperación, costo, contribución y rentabilidad explícitamente desconocida |
| `ai` | Proveedor, presupuesto y gasto en micro-USD |
| `unknown_inputs` | Entradas económicas faltantes |
| `privacy` | Constantes de minimización |

## Versionado y compatibilidad

- Cambios aditivos opcionales: misma versión menor documentada.
- Campos nuevos obligatorios o cambios de tipo: nueva versión de esquema
  (`control-projection-v2`) y periodo de convivencia.
- Un consumidor debe ignorar/rechazar `schema` desconocido, no reinterpretarlo.

## Evidencia

`scripts/test-bcc-control-contract.php`: valida documento vacío y poblado,
rechaza campos faltantes, tipos incorrectos, propiedades adicionales,
violaciones de `const`/`enum` y detecta teléfonos, correos, BSUID y claves
prohibidas sembradas.
