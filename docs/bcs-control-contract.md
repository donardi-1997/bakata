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

## Transporte de lectura sin wp-cli

PROD no garantiza el binario `wp`. El colector existente
(`infra/ops-control/collect_bcs.py`) ejecuta por SSM un comando fijo que
descubre el contenedor de WordPress y corre:

```sh
php /var/www/html/wp-content/plugins/bakata-core/bin/bcs-control-projection.php
```

- **Permisos:** reutiliza la sesión SSM autenticada (`AWS-RunShellScript`) y el
  usuario del contenedor WordPress. No crea IAM, roles, credenciales, listeners
  de red ni endpoints públicos; no consulta MariaDB directamente.
- **Descubrimiento en el runtime compuesto:** se seleccionan contenedores con
  la etiqueta `bakata.release` y mount `/var/www/html`; debe existir
  **exactamente uno** o la lectura falla (`exit 3`). No se usa la etiqueta
  histórica `bakata.purpose=isolated-wp-recovery` ni el nombre físico del
  contenedor.
- **Entrada fija:** el script no acepta argumentos y solo corre bajo `PHP_SAPI
  === 'cli'`; no hay entrada de llamador que llegue a un shell.
- **Lectura:** `get_option('bakata_bcs_control_projection')` mediante
  `wp-load.php`. Nunca escribe la opción.
- **Frescura:** la evalúa el consumidor (`bcs_projection`, `max_age=1800` s). Un
  documento viejo se etiqueta `stale`, nunca se oculta ni se reinventa.
- **Integridad:** el script exige `schema=bakata-bcs-control-v1`,
  `privacy.aggregate_only=true` y `privacy.contains_pii=false`; el colector
  revalida el esquema completo y rechaza PII antes de renderizar.
- **Límites:** salida máxima 65.536 bytes; `option` ausente o no-array se trata
  como no disponible.
- **Estados del script:** `0` ok, `3` no disponible, `4` demasiado grande,
  `5` contrato inválido, `64` uso incorrecto, `69` `wp-load.php` ausente.
- **Estados del colector:** `host-read-failed`, `host-output-invalid`,
  `projection-invalid`, `projection-size`, `projection-encoding`. Control
  muestra "no disponible", nunca ceros ficticios.
- **Escritor del export privado:** `ControlProjection::exportTo()` valida el
  documento, escribe atómicamente `control-projection.json` (temporal + rename,
  modo 0640) en un directorio existente que no sea symlink y se niega si el
  destino es symlink. `Runtime` agenda el hook horario solo cuando
  `BAKATA_BCS_EXPORT_DIR` está definido; sin esa variable no hace nada.
- **Lector del export:** `collect_bcs.read_export` exige archivo regular (no
  symlink), owner 33/0, modo 640/600 y tamaño máximo 65.536 bytes.

Evidencia en sandbox aislado (instancia `9d72cd`, WordPress + WooCommerce +
Bakatá Core reales): opción válida → salida 0 y roundtrip de 1.041 bytes;
sin opción → 3; `contains_pii=true` → 5; documento sobredimensionado → 4; la
opción no cambió tras las lecturas. Pruebas offline:
`scripts/test-bcc-control-contract.php`,
`scripts/test_bcs_projection_transport.py` y
`scripts/test_bcs_projection_consumer.py`.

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
| `metrics` (opcional) | Agregados del periodo: tasa de resolución, latencia de primera respuesta, CSAT promedio, costo por resolución y mensajes por conversación; `null` cuando no hay datos, nunca cero ficticio |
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
