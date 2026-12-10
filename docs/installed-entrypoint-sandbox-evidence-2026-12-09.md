# Entrypoint instalado y Docker sandbox — 2026-12-09

## Ensayo integral nativo pendiente de Full CI

`scripts/test_runtime_installed_github.py` instala los 14 archivos con pins y
modos verificados, ejecuta el wrapper real y usa los defaults productivos sin
callbacks. Solo admite root en un GitHub-hosted Ubuntu 24.04 efímero, despacho
manual, daemon Docker nativo local vacío y ausencia de todos los paths/recursos
reservados. Crea WP/Woo/MariaDB reales con datos sintéticos y red interna.

Se incorpora al inicio del lane existente `backup_restore` y su equivalente
serial en `ci.yml`, solo para `workflow_dispatch`. El inventario de pasos
requeridos se actualiza explícitamente; no se añade otra VM ni se sustituye
Full CI por un workflow paralelo. El resultado integral todavía no se declara
PASS: debe observarse en el SHA exacto despachado.

Cobertura implementada: policy inválida no muta runtime; smoke 500 produce
rollback real sin marcador; promoción correcta crea marcador; repetición
conserva ID; regreso a la release anterior conserva DB. Cada estado compara
mounts, hashes, HTTP, CLI y marcador DB. No acredita migraciones comerciales.
El proxy fixture conserva la IP inicial durante toda la transacción, igual que
el proxy productivo. Cada identidad rechaza una IP diferente antes de comprobar
HTTP/CLI; no se vuelve a resolver el endpoint tras cada recreación. Los nombres
de contenedor se reclaman para cleanup antes de `docker run`, cubriendo fallo
de arranque después de creación.

## Resultado y límite de aceptación

**Parcial, no aprobación del entrypoint instalado completo.** Se ejecutaron dos
pruebas diferentes; no se suman como si fueran una prueba integrada:

1. El shell wrapper, entrypoint Python y módulos **copiados sin modificaciones**
   al layout instalado rechazan entradas y políticas inválidas mediante
   subprocess real del wrapper. Sin callbacks inyectados.
2. El adapter real recrea WordPress con WooCommerce/MariaDB reales, cambia MP
   oficial → candidato → oficial y recupera una interrupción de proceso real.
   Usa sus argumentos de sandbox existentes, **no** el entrypoint instalado.

No PROD, TEST, SSM, proveedores, pedidos, pagos, despliegues ni commits. No se
ejecutó Full CI. Este subagente no modificó el manifest; la repetición final
después de la actualización del principal informa `matches_package_pin=true`
para todos los archivos instalados. Eso verifica bytes, no autoriza despliegue.

## Prueba del entrypoint

Nuevo archivo: `scripts/test_runtime_installed_entrypoint_sandbox.py`.

WSL root permite `unshare -m --propagation private`. El test exige namespace
distinto y rechaza propagación compartida antes de montar tmpfs sobre
`/usr/local`, `/etc`, `/srv`, `/var/lib`, `/var/backups` y `/run`. Estos mounts
existen solamente en el namespace hijo. El socket Docker queda oculto:
ninguna consulta del entrypoint puede alcanzar contenedores compartidos.

La instalación usa los destinos del manifest, pero copia los bytes actuales
del checkout y verifica igualdad con sus fuentes. Crea un release sintético,
inmutable y root-owned; usa los fixed paths, sin `--base`, monkeypatches,
adaptadores falsos ni callbacks runtime/smoke/policy.

Resultado final: **1 test aprobado, 1.223 s**, nueve invocaciones:

| Caso | Rechazo real |
|---|---|
| SHA inválido | wrapper exit 1, sin JSON |
| Correlación inválida | wrapper exit 1, sin JSON |
| Policy ausente | `migration-policy-unverified` |
| Digest ajeno | `migration-policy-unverified` |
| Policy desconocida | `migration-policy-unverified` |
| Evidencia vacía | `migration-policy-unverified` |
| Policy 0644 | `migration-policy-unverified` |
| Policy válida, sin backup | `no-backup` |
| Repetición idéntica | `no-backup` |

Comprueba que no se crea activation marker ni journal y que current permanece
intacto. **“Autorización inválida” aquí significa policy/custodia/digest y
argumentos inválidos, no autenticación IAM/SSM ni un token del shell wrapper.**

## Docker real

Se amplió `scripts/test_runtime_adapter_docker.py` reutilizando el harness
`WordPressDatabaseRehearsal`. Ambos scripts adquieren y liberan
`SlotManager.acquire`; se usó el directorio compartido Windows/WSL
`/mnt/c/Users/25fel/AppData/Local/Bakata/slots`.

Daemon Windows observado:
`061abdce-f31f-4800-8661-53b922438bfe|docker-desktop|29.7.2|Docker Desktop (containerized)`.
Se reutilizaron las imágenes digest WP/MariaDB/CLI documentadas en
`docs/runtime-adapter-inputs-2026-12-09.md`; `--pull=never`, sin builds/downloads.
Se reutilizaron los ZIP locales MP oficial, candidato canónico y Woo 11.3.1
del directorio temporal aprobado. El staging verifica MP y el harness verifica
el SHA de Woo antes de instalarlo.

Última ejecución: **1 test aprobado, 115.039 s**, un test padre opt-in skipped.
Red interna exclusiva, nombres aleatorios `bakata-sbx-<id>-prod-*`, cero
puertos publicados, volúmenes nuevos, datos y contraseñas sintéticos; cleanup
exclusivo en `finally`, slot liberado `true`.

```json
{
  "proof": "real-runtime-adapter-swap-recovery",
  "canonical_ids": [
    "e7ef0ca364f88bd7fea2a6ab3275bb6acda7106e73c2f59009d0fc2111d8382c",
    "ed65babbe2346c0d8de89cb8c3cce529368f8f245d1059b5c863e4b157acafb1",
    "53c52dab08da65bf345d1516188d6b7174bc7b6318e361636399d41cebabcf82",
    "53c52dab08da65bf345d1516188d6b7174bc7b6318e361636399d41cebabcf82"
  ],
  "distinct": 3,
  "official_seller_sha256": "28daf398d0d7f5bb84f2a2ae0b734b6931fa1c14c3a5ed53d58e2b636774a8cf",
  "commercial_data_marker": "preserved",
  "database_container_replaced": false,
  "idempotent_apply": true,
  "http_cli_database_identity": true,
  "interruption": "real-subprocess-killed-after-durable-journal",
  "installed_entrypoint_tested": false,
  "production_activation": false
}
```

Cada transición verifica ID canónico, labels, mounts bind readonly, red y
ausencia de puertos. Un plugin fixture devuelve por HTTP real el hash efectivo
de Seller.php, el marcador de DB y Woo activo. Se compara con PHP del
contenedor y WP-CLI con mounts del mismo release. Se conserva ID de MariaDB,
Woo 11.3.1 y marcador DB; aplicar de nuevo no recrea el contenedor.

La interrupción ahora mata un subprocess adapter real tras observar el journal
durable, no usa `adapter.fault`. **No garantiza que la señal ocurra después de
stop/disconnect**: el punto probado es journal persistido antes de completar el
swap. La recuperación borra el journal y verifica identidad y datos. No prueba
restauración de backup ni migraciones de datos.

## Runner nativo implementado; ejecución pendiente

Se añadió `scripts/test_runtime_installed_github.py` al lane de backup de
`ci.yml`. La propuesta inicial de workflow separado se retiró antes de publicar:
el ensayo usa el runner existente de Full CI, sin secretos ni credenciales AWS,
con permisos `contents: read`.

El test exige root, `GITHUB_ACTIONS=true`,
`RUNNER_ENVIRONMENT=github-hosted`, evento `workflow_dispatch`, workspace
correcto y Ubuntu 24.04 con `/opt/hostedtoolcache`. Rechaza Docker remoto/Desktop,
contenedores preexistentes, nombres de red/volúmenes reservados, fixed paths ya
existentes y puerto 8080 ocupado. No hay flag para omitir estas guardas.

Instala todos los archivos con hashes, bytes y modos del manifest, incluido el
wrapper real 0755. Usa directamente los defaults y fixed paths del adapter en
la VM efímera: ninguna sustitución de constantes, callbacks o Docker falso.
Releases sintéticos de theme/core válidos, WP/Woo 11.3.1/MariaDB reales,
guard MU de correo/HTTP/cron y red interna sin puertos publicados.

No descarga MP: el ensayo MP acreditado permanece separado. Woo ZIP se reutiliza
si está presente en cache; de otro modo se descarga y valida el SHA completo
antes de instalar. Las tres imágenes se inspeccionan antes de cualquier pull
por digest.

Secuencia implementada: backup fresco de DB y wp-config sintéticos; rechazo de
policy ligada a digest ajeno; candidate swap con smoke proxy real HTTP 500 y
rollback al anterior HTTP 200, sin activation marker; luego éxito, marker
creado, repetición sin recreación y retorno al release inicial. Verifica mounts
nativos exactos readonly, hash efectivo de core vía PHP/HTTP/WP-CLI, Woo activo,
marcador DB e ID de MariaDB conservado. Cleanup solo recursos y paths
previamente reclamados ausentes; sin prune. Slot adquirido/liberado.

**No ejecutado en GitHub todavía; no se declara PASS integrado.** La invocación
local WSL confirmó rechazo `github-hosted-only` antes de mutaciones. Debe
despacharse `python scripts/bci.py full` desde la revisión publicada por el
principal; los resultados locales anteriores no sustituyen ese despacho.

## Bloqueos restantes para afirmar la prueba integrada

- Resuelto: el principal añadió el wrapper real y su fila 14 del manifest; el
  test local instalado ya verificó sus bytes/modo y lo ejecutó.
- `RuntimeAdapter()` del entrypoint fija nombres de contenedor, volumen y red
  PROD. Un mount namespace aísla archivos, **no** nombres del daemon Docker
  compartido. Por eso no se ejecutó ese adapter default contra el socket real.
  El nuevo job GitHub-hosted proporciona ese daemon independiente sin modificar
  los defaults. Falta su ejecución real.
- Docker Desktop reescribe binds WSL. El harness directo usa la opción existente
  `desktop_bind_translation=True` con identidad verificada por bytes; el
  entrypoint no la habilita y el contrato productivo exige rutas directas. El
  nuevo job usa Docker nativo; falta comprobarlo allí.
- El principal debe cerrar source commit y Full CI del SHA final. Este ensayo
  no sustituye ese gate; la repetición instalada ya coincide con los pins locales.

## Reproducir

Desde este checkout en WSL root, con las rutas locales existentes:

```sh
export BAKATA_LOCK_DIR=/mnt/c/Users/25fel/AppData/Local/Bakata/slots
BAKATA_INSTALLED_ENTRYPOINT_TEST=1 \
  /usr/bin/python3 scripts/test_runtime_installed_entrypoint_sandbox.py
BAKATA_ADAPTER_DOCKER_TEST=1 \
BAKATA_MP_ZIP=/mnt/c/Users/25fel/AppData/Local/Temp/opencode/woocommerce-mercadopago-8.11.0.zip \
BAKATA_MP_CANDIDATE_ZIP=/mnt/c/Users/25fel/AppData/Local/Temp/opencode/mp-admin-outage-canonical.zip \
BAKATA_WOO_ZIP=/mnt/c/Users/25fel/AppData/Local/Temp/opencode/security-remediation-assets/woocommerce.11.3.1.zip \
  /usr/bin/python3 scripts/test_runtime_adapter_docker.py
```

`python scripts/bci.py fast`: 43 pass, 4 skip, 0 fail; lockfiles,
seguridad, diseño, header y ambas configuraciones Compose aprobados localmente.
No es aprobación para integrar/desplegar.
