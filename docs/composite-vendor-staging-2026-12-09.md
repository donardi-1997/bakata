# Empaquetado del adaptador y MP dentro de la release compuesta

Estado: staging offline y pruebas aisladas; no adaptador activo ni despliegue
autorizado. PROD/TEST permanecen sin cambios.

## Un único manifiesto y una única identidad

`stage_mp_layer()` amplía el builder existente
`scripts/bakata_candidate_runtime_layer.py`. No crea otro sistema de releases
ni `release-manifest.json`: conserva el formato de Intelligence/Control
`runtime-manifest.json`, `bakata-composite-runtime-v1`, con inventario completo
de core, tema, assets y vendor. El digest de los bytes del manifiesto identifica
el conjunto; `source_commit` sigue identificando el BPR base, **no** el commit
del generador del vendor ni necesariamente HEAD.

El base requiere pin SHA independiente y verificación del árbol. El caller debe
retener en el ledger existente el SHA BPR, digest base, SHA del generador y ZIP
vendor. El resultado de staging devuelve la procedencia vendor/base sin
insertar otro manifiesto en la release. No afirmar que una release basada en
BPR histórico contiene Core actual: el candidato comercial final necesita BPR
construido desde su SHA real y Full CI correspondiente.

Solo se aceptan dos artefactos externos exactos:

- MP oficial 8.11.0:
  `07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989`.
- Candidato de indisponibilidad #389:
  `789cb8aa1ae8f83c331f965585aee4ce084e7485b02afdc3b6a7ce7fa5deddf0`.

Generar **ambas** releases desde el mismo base sin MP. Un base que ya contiene
vendor se rechaza para evitar sustituciones implícitas. Scratch privado POSIX,
permisos 0444/0555, sin enlaces, inventario exacto, fsync y publicación atómica.
El ZIP se procesa desde los mismos bytes fijados por hash, no se reabre tras
validarlo. Nunca se instala sobre un plugin activo.

## Mounts y rollback

`composite_mount_override()` amplía el módulo de mounts existente. Produce los
mismos tres binds read-only, con `create_host_path=false`, para WordPress y CLI:
tema Bakatá, Bakatá Core y **todo** `woocommerce-mercadopago`.

Un base antiguo que solo monta core/tema no es un rollback vendor completo y se
rechaza. Cambiar el puntero no modifica contenedores existentes: A1 debe usar la
extensión `runtime_apply` del ejecutor para recrear y comprobar ambos
consumidores. No crear un marcador de consumo sobre la base de este helper.

## Hallazgo y layout del paquete de Control

El wrapper leído en PROD invoca
`/usr/local/lib/bakata/release_executor.py`. Copiar solamente el ejecutor o
aplanar sus dependencias rompe la ruta relativa de la gramática Intelligence.
El layout preparado conserva rutas del checkout debajo de ese directorio:

```text
release_executor.py                 # shim de infra/ops-control/release_executor.py
scripts/bakata_prod_release_executor.py
scripts/bakata_candidate_runtime_layer.py
scripts/bakata_release_mounts.py
scripts/bpr_qa_artifact.py
scripts/bpr_qa_rehearsal.py
services/intelligence/intelligence/__init__.py
services/intelligence/intelligence/composite_runtime.py
```

La dependencia transitiva `bpr_qa_rehearsal.py` es necesaria porque la importa
`bpr_qa_artifact.py`; importarla no ejecuta operaciones QA. No llamar a sus
entrypoints desde el adapter de PROD. El shim no instala nada ni concede
activación. Paquete root-owned/no writable por el servicio; instalación,
hashes del paquete, binding SSM y actualización del wrapper requieren revisión
de A1 y ventana aprobada. No cambiar en vivo la ruta o importar desde un
checkout mutable.

La prueba copia ese paquete a un directorio aislado, ejecuta Python `-I` sin
checkout/PYTHONPATH y verifica una release compuesta. Invoca el shim solo con
`--base` desechable y confirma `blocked/runtime-activation-pending`. Al retirar
la gramática, la verificación falla cerrada.

## Evidencia aislada

`python3 scripts/test_bci_composite_vendor.py`: staging, reutilización, pins,
inventario alterado, rechazo de rollback incompleto, paquete y archivo enlazado.

Prueba pesada opt-in bajo cupo del toolkit:

```sh
BAKATA_MP_COMPOSITE_TEST=1 \
BAKATA_MP_ZIP=/ruta/woocommerce-mercadopago.8.11.0.zip \
BAKATA_MP_CANDIDATE_ZIP=/ruta/mp-admin-outage-canonical.zip \
python3 scripts/test_mp_composite_mounts.py
```

Resultado: 1/1 aprobado, 13.790 s (no RTO productivo).
Contenedores reales distintos: `767e49c3…`, `6a392954…`, `e811641a…`.
Hashes de Seller.php observados por PHP:
`28daf398…` → `b4909c44…` → `28daf398…`.
Tres mounts read-only, red `none`, intento de escritura rechazado,
override idéntico para WordPress/CLI y base intacto.

Los runtimes del test (`cb307414…` y `f499f163…`) contienen core/tema
**sintéticos** y vendor MP real. No son candidatos comerciales ni prueban
arranque WP/DB con esos mounts. El arranque MP/Woo/Blocks/admin se probó por
separado en #389; no sumar ambas pruebas como si fuera una aceptación E2E
única. Recursos exclusivos `bakata-sbx-<id>-prod-*` eliminados.

Preflight: 0 fallos; warnings de Composer, PATH, Playwright y puerto 8080 ajeno
no afectan esta prueba sin puertos. El wrapper `dev_slot.py run` tenía un error
de argumento al constructor: se notificó a A4 y se usó la API pública del mismo
SlotManager. Cupo compartido 0 adquirido y liberado en finally (`True`), sin
evadir límites ni tocar recursos de otros agentes.

## Criterios pendientes para A1/A2

Confirmar layout/hash del paquete, baseline recuperable que incluya todo MP,
BPR final auténtico, mounts WP/CLI efectivos, arranque WP/DB y migraciones
compatibles, fence de escritores y reconciliación comercial. Las decisiones
de política y la autorización específica de la ventana siguen pendientes.
Conservar `deploy_enabled=false` e Intelligence `activation=false`.
No hay GO comercial ni instalación de MP mediante esta entrega.
