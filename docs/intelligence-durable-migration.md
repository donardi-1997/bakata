# Migración durable de Intelligence (preparación offline)

Herramienta: `scripts/intelligence_migration.py`. Pruebas: `tests/test_intelligence_migration.py`.
Este bloque **no autoriza** transferir Intelligence, renovar la policy, limpiar el retry hold,
refundir presupuesto, reiniciar servicios ni activar el reader. Sol (A7) es el único operador
remoto; A9 trabaja solo offline sobre copias locales privadas.

## Invariantes del censo fuente

- 130 productos únicos, 13 páginas, `next_page` 14, `budget_charged` 43, `retry_hold` presente,
  3 ventanas adoptadas y 1 abandono histórico; `active` nulo y estado incompleto.
- `archive_device` / `archive_inode` del checkpoint pertenecen al `bridge.sqlite` **origen**.
  Cambian al migrar: el import los conserva y un `rebind` explícito, con evidencia, los reconcilia.
  Nunca se falsifica el binding ni se salta el guard `verified()`.
- El `ledger.sqlite` histórico bajo `abandoned-*/live/runs/...` conserva modo 0640 y su contenido.
- No se copian secretos ni PKI. Destinos nuevos y privados; registros 0600.

## Procedimiento

1. **Quiesce**: timer inactivo/deshabilitado, servicio detenido, sin claim activo y sin
   sidecars `-journal`, `-wal` o `-shm` (un sidecar vacío también rompe la lectura read-only).
2. **Export** (fuente abierta solo en modo lectura, snapshot con la API `backup` de SQLite):
   ```powershell
   python scripts/intelligence_migration.py export --root <catalog-census> --archive <bridge.sqlite> --output <paquete> --expect-unique-products 130 --expect-pages 13 --expect-next-page 14 --expect-budget-charged 43 --expect-windows 3 --expect-window-receipts 4 --expect-retry-hold
   ```
3. **Import** a un destino nuevo y vacío:
   ```powershell
   python scripts/intelligence_migration.py import --package <paquete> --destination <destino>
   ```
   El binding queda `pending-rebind`; `verify` falla a propósito hasta reconciliarlo.
4. **Rebind** con aprobación explícita:
   ```powershell
   python scripts/intelligence_migration.py rebind --destination <destino> --import-receipt <destino>/import-receipt.json --approval-ref <referencia>
   ```
   Solo actualiza `archive`, `archive_device` y `archive_inode` mediante CAS y añade la fila
   `BINDING#RECONCILE#<epoch>` al ledger. Nunca se ejecuta dos veces.
5. **Verify** read-only, repitiendo las expectativas:
   ```powershell
   python scripts/intelligence_migration.py verify --destination <destino> --expect-unique-products 130 --expect-pages 13 --expect-next-page 14 --expect-budget-charged 43 --expect-windows 3 --expect-window-receipts 4 --expect-retry-hold
   ```
6. **Evidencia**: `<paquete>/export-receipt.json`, `<destino>/import-receipt.json` y
   `<destino>/root/binding-reconciliation.json`, más la fila de reconciliación del ledger.

## Garantías y negativas

- El snapshot se re-verifica por *logical digest* (esquema + multiset de filas), no por bytes:
  SQLite puede reorganizar páginas sin cambiar el contenido.
- Los recibos incluyen SHA-256 e identidad (`dev`, `ino`, tamaño, mtime, modo) de origen y destino.
- `rebind` exige: recibos intactos, checkpoint sin cambios, binding aún el de origen, bridge con
  hash y digest del origen exportado y referencia de aprobación válida.
- Aborta ante integridad SQLite inválida, sidecar caliente, archivo desconocido, artefacto de
  activación (`*.service`, `*.timer`, `active`, ...), binding alterado o evidencia manipulada.
- No lee `/etc/bakata/...`, no toca systemd/timers, no llama proveedores y no transfiere Intelligence.

## Pruebas

```powershell
python -m unittest discover -s tests -p "test_intelligence_migration.py" -v
python scripts/bci.py fast
```

`fast` es obligatorio durante la iteración; Full CI lo consolida Sol sobre el bloque, no este
worktree de forma independiente.
