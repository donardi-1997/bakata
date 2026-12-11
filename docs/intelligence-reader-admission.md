# Admisión del lector ligada al runtime comercial compuesto

Fecha: 2026-12-09. Estado: implementado y probado offline. No activa el lector.
`activation=false`.

## Contrato

La admisión del lector se liga a tres identidades estables, **nunca** a nombres
o IDs de contenedores transitorios:

1. Host de producción: registro root-only
   `/etc/bakata/research/production-host.json`
   (`bakata-production-host-v1`).
2. Runtime comercial: manifiesto `bakata-composite-runtime-v1` en
   `/srv/bakata/releases/.../runtime-manifest.json`, identificado por el
   SHA-256 de sus bytes exactos (el mismo que usa el nombre del release).
3. Release del lector: recibo inactivo
   `/var/lib/bakata-research/census-install-transaction/installed.json`
   (`bakata-census-install-v1`, `CENSUS_INACTIVE_INSTALL_PASS`).

La admisión durable es
`/etc/bakata/research/reader-admission.json` (root 0600, JSON canónico):

```json
{"approval_ref":"census-reader-admission-2026-12-09",
 "approved_at":1796830000,
 "composite_runtime":{"manifest":"/srv/bakata/releases/<dir>/runtime-manifest.json",
   "sha256":"<64 hex>","source_commit":"<40 hex>"},
 "full_ci":48340111014,
 "host_sha256":"<sha256 del registro de host canónico>",
 "reader_package_sha256":"<64 hex>",
 "reader_release_sha":"<40 hex>",
 "schema":"bakata-reader-admission-v2",
 "state":"READER_ADMISSION_APPROVED",
 "valid_until":1796833600}
```

Vigencia máxima: 30 días desde `approved_at`. Un registro vencido, no
canónico, con permisos incorrectos o con cualquier identidad distinta falla
cerrado.

## Procedimiento exacto

Solo lectura para observar:

    cat /etc/bakata/research/production-host.json
    python -c "from intelligence.production_host import read; print(read())"
    ls -la /srv/bakata/releases
    sha256sum /srv/bakata/releases/<dir>/runtime-manifest.json
    cat /var/lib/bakata-research/census-install-transaction/installed.json

Verificar el manifiesto y su identidad:

    python -c "from intelligence import composite_runtime as c; m=c.read('/srv/bakata/releases/<dir>/runtime-manifest.json'); print(m['source_commit'], c.identity(m))"

Escribir la admisión root 0600 y publicarla:

    python scripts/research_reader_admission.py --admission /root/reader-admission.json

La instalación valida en vivo host, manifiesto y recibo antes de escribir.
Repetir la misma admisión devuelve `{"state":"unchanged"}`.

## Readmisión tras despliegue o rollback comercial

Un despliegue comercial crea un nuevo runtime compuesto; un rollback puede
restaurar el anterior. En ambos casos la admisión existente deja de coincidir y
el lector falla cerrado.

1. Observar el manifiesto activo y su SHA-256 (paso anterior).
2. Emitir una nueva admisión con el nuevo `sha256` y `source_commit`, el mismo
   host y la misma release del lector.
3. Ejecutar el CLI con `--replace`. La admisión anterior se archiva una sola vez
   como `reader-admission.previous.json`; nunca se sobrescribe.
4. Si el archivo previo ya existe, reconciliarlo manualmente antes de otra
   migración.
5. Si el rollback restaura exactamente la identidad anterior y la admisión
   sigue vigente, no se necesita una nueva.

## Orden de verificación en arranque

`research_live_census_boot`, `research_live_historical_stop` y
`research_boot_production_preflight` verifican primero el host y después la
admisión. Sin host o sin admisión no se habilitan ventanas ni se abren egresos.

## Matriz de pruebas independientes

| Control | Prueba |
|---|---|
| Identidad de host y migración | `test_production_host.py` |
| Admisión ligada al runtime compuesto, deriva y readmisión | `test_reader_admission.py` |
| Aislamiento de worker/proxy/database | `test_research_live_shape.py`, `test_research_live_proxy.py`, `test_research_credentials.py` |
| Watchdog del lector | `test_research_reader_stop_watchdog.py`, `test_research_reader_window.py` |
| Revocación, pausa y checkpoint | `test_catalog_census_runtime.py`, `qa/intelligence-admin.mjs` |
| Cierre de egreso y recuperación | `test_research_live_egress.py`, `test_research_live_guarded_boot.py`, `test_catalog_census_host_runtime.py` |
| Historial y deduplicación | `test_catalog_census_coordinator.py`, `test_dropify_census.py` |

## Límites

Esto es una expectativa administrativa root-only, no una firma criptográfica.
La autoridad real sigue en IAM, Roles Anywhere, las ventanas aprobadas y el
watchdog. No concede permiso al proveedor, no publica productos y no modifica
WooCommerce.
