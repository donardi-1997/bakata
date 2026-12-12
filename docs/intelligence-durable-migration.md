# Migración durable de Intelligence (preparación offline)

Herramienta: `scripts/intelligence_migration.py` (v2). Pruebas:
`tests/test_intelligence_migration.py`. Este bloque **no autoriza** transferir Intelligence,
renovar la policy, limpiar el retry hold, refundir presupuesto, reiniciar servicios ni
activar el reader. Sol (A7) es el único operador remoto; A9 trabaja offline sobre copias
locales privadas.

## Invariantes del censo fuente

- 130 productos únicos, 13 páginas, `next_page` 14, `budget_charged` 43, `retry_hold`
  presente, 3 ventanas adoptadas y 1 abandono histórico; `active` nulo, estado incompleto.
- `archive_device` / `archive_inode` pertenecen al `bridge.sqlite` **origen**. Cambian al
  migrar: el import los conserva y un `rebind` explícito, con evidencia, los reconcilia.
  Nunca se falsifica el binding ni se salta el guard `verified()`.
- El `ledger.sqlite` del abandono conserva modo 0640; es la **única** excepción 0640.
- No se copian secretos ni PKI. Destinos nuevos y privados; registros 0600.

## Procedimiento

1. **Quiesce**: timer inactivo/deshabilitado, servicio detenido, sin claim activo y sin
   sidecars `-journal`, `-wal` o `-shm` (uno vacío también rompe la lectura read-only).
2. **Export** (fuente solo lectura, snapshot por la API `backup`, staging atómico):
   ```powershell
   python scripts/intelligence_migration.py export --root <catalog-census> --archive <bridge.sqlite> --output <paquete> --expect-unique-products 130 --expect-pages 13 --expect-next-page 14 --expect-budget-charged 43 --expect-windows 3 --expect-window-receipts 4 --expect-retry-hold
   ```
   El recibo incluye estabilidad del árbol (inventario antes/después), identidades y hashes.
3. **Import** a un destino nuevo, con el SHA del recibo fijado externamente
   (aprobación/BAB, nunca leído del propio paquete):
   ```powershell
   python scripts/intelligence_migration.py import --package <paquete> --destination <destino> --expect-export-sha256 <sha-aprobado>
   ```
   Valida esquema, rutas cerradas (sin `..`, absolutas, backslash, unidad Windows, symlinks
   ancestros, hardlinks ni duplicados) y modos contra la política propia **antes de escribir**.
   El binding queda `pending-rebind`; `verify` falla a propósito.
4. **Rebind** con aprobación explícita. Antes de tocar el ledger publica un intent durable
   `binding-reconciliation-pending.json`; después hace CAS exacto de `archive`,
   `archive_device`, `archive_inode` y añade `BINDING#RECONCILE#<epoch>` en una sola
   transacción:
   ```powershell
   python scripts/intelligence_migration.py rebind --destination <destino> --import-receipt <destino>/import-receipt.json --approval-ref <referencia>
   ```
5. **Recovery**: si el proceso cae entre el commit y el recibo final, `rebind` no se repite
   a ciegas. `reconcile` verifica el estado exacto y completa (o reanuda con la aprobación
   exacta) sin rollback de datos:
   ```powershell
   python scripts/intelligence_migration.py reconcile --destination <destino> [--approval-ref <referencia>]
   ```
6. **Verify** read-only, repitiendo expectativas:
   ```powershell
   python scripts/intelligence_migration.py verify --destination <destino> --expect-unique-products 130 --expect-pages 13 --expect-next-page 14 --expect-budget-charged 43 --expect-windows 3 --expect-window-receipts 4 --expect-retry-hold
   ```
7. **Evidencia**: `<paquete>/export-receipt.json`, `<destino>/import-receipt.json`,
   `<destino>/root/binding-reconciliation(-pending)?.json` y la fila del ledger.

## Garantías y negativas

- Snapshot SQLite por `backup` desde fuente `mode=ro`; se re-verifica *logical digest*
  (esquema, multiset de filas, `sqlite_sequence` incluido), no bytes.
- El árbol fuente se inventaría **antes** de inspeccionar y de nuevo después de todos los
  snapshots, con re-stat de sidecars y repetición de la inspección semántica; cualquier
  cambio (path, identidad, SHA-256, sidecar) aborta. Un fallo no publica el destino final.
- El inventario hashea contenido solo de rutas allowlisted. Secretos/PKI aportan únicamente
  metadata (tamaño, mtime, modo, inodo); su contenido nunca se abre, hashea ni transporta.
  Una ruta desconocida falla cerrada antes de leer bytes.
- Import usa staging privado con lock por destino, limpia solo staging obsoleto propio y
  publica con `rename` atómico bajo un directorio padre privado; nunca deja final parcial.
  El lock rechaza ancestros escribibles por otros: root-owned `0777`/`0775` sin sticky se
  rechazan, `1777` sticky se permite (excepción de protocolo tipo `/tmp`), y `0755`/`0700`
  se aceptan. Un ancestro del usuario con escritura para otros se rechaza sin excepción.
- Recibos con SHA-256 e identidad (`dev`, `ino`, tamaño, mtime, modo, uid, gid, nlink) de
  origen y destino; metadatos JSON antes/después. En plataformas sin semántica POSIX el
  recibo declara `platform.mode_exact=false`; no se afirma preservación exacta.
- Política de modos: `0600` general y `0640` únicamente para el `ledger.sqlite` histórico
  bajo `abandoned-*`; la ruta puede llevar prefijos `root/` o `archive/`.
- JSON de evidencia: se acepta gramática válida con whitespace/reordenamiento (claves
  duplicadas y números no finitos se rechazan) y se copian los **bytes exactos**, sin
  reserializar. Los registros que el censo interpreta semánticamente (`run.json`,
  `abandoned.json`) siguen exigiendo forma canónica; no se promete compatibilidad con
  cualquier variante histórica: si no se soporta, el export falla antes de publicar.
- `rebind` exige recibos intactos, checkpoint sin cambios, binding aún el de origen, bridge
  con hash y digest del origen exportado y referencia de aprobación válida. Nunca dos veces.
  Un pending intent durable permite recuperar un crash entre commit y recibo mediante
  `reconcile` verificado (CAS exacto), sin retry ciego ni rollback de datos.
- Aborta ante integridad SQLite inválida, sidecar caliente, archivo desconocido, artefacto de
  activación (`*.service`, `*.timer`, `active`, ...), binding alterado o evidencia manipulada.
- No lee `/etc/bakata/...`, no toca systemd/timers, no llama proveedores y no transfiere
  Intelligence.

### Modelo de confianza del pin

`--expect-export-sha256` debe venir de una aprobación externa de Sol/operador (out-of-band).
El pin autentica el manifiesto **solo si el pin es confiable**; no autentica al actor que
invoca la herramienta ni sustituye aprobaciones. No se añaden firmas, PKI, IAM ni frameworks:
la disciplina es operador + BAB + registro GitHub.

### Límites de las pruebas

Los tests de recuperación inyectan excepciones en los puntos de commit/publicación; **no**
simulan pérdida de energía real. El orden `pending → CAS → final → unlink` y los `fsync` son
un argumento de diseño verificable por inspección, no una prueba física de durabilidad.

## Pruebas

```powershell
python -m unittest discover -s tests -p "test_intelligence_migration.py" -v
python scripts/bci.py fast
```

La suite debe pasar también en POSIX real sobre ext4 (WSL, sin Docker), no solo en
Windows: 45 tests, sin skips en POSIX. En Windows los skips son solo integraciones de
filesystem (symlink, modo POSIX, FIFO y padre privado); la lógica de política de modos se
prueba en ambas plataformas con modos explícitos.

`fast` es obligatorio durante la iteración; Full CI lo consolida Sol sobre el bloque.
El fallo Windows preexistente `test_bci_commerce_proxy` (`faulthandler.register` es
Unix-only) no pertenece a este bloque.
