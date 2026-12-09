# Insumos reproducibles del adaptador de runtime (2026-12-09)

Manifiesto asociado a #427 y a la revisión A1. Sin secretos, datos
comerciales reales ni cambios en PROD/TEST. Los ZIP de terceros permanecen
fuera de Git; el repositorio solo contiene generadores y pruebas.

## Daemon Docker compartido

Antes de reconstruir o reutilizar imágenes, comparar en **cada** host:

```sh
docker info --format '{{.ID}}|{{.Name}}|{{.ServerVersion}}|{{.OperatingSystem}}'
```

Lectura actual:

```text
Windows: 061abdce-f31f-4800-8661-53b922438bfe|docker-desktop|29.7.2|Docker Desktop (containerized)
WSL:     061abdce-f31f-4800-8661-53b922438bfe|docker-desktop|29.7.2|Docker Desktop (containerized)
```

Mismo daemon (mismo ID). Si los IDs difieren, **no** asumir que una imagen
local existe en el otro host: reconstruir desde el digest fijado y verificar de
nuevo. Driver `overlayfs`; WSL Ubuntu 24.04; Python 3.12 en WSL.

## Imágenes fijadas

| Uso | Referencia exacta | Identidad observada |
|---|---|---|
| WordPress | `wordpress@sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5` | digest de referencia |
| MariaDB | `mariadb@sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5` | digest de referencia |
| WP-CLI | `wordpress@sha256:fc50189ac8d3256891d0d964f8d80cf62189eb6262f53c7fd8bfc40debd71029` | mismo digest que el servicio `cli` de `compose.yaml` |

No se usa `bakata-wp-cli:7.1.5`: su ID local `sha256:c52f84ed…` no deriva del
digest fijado y no tiene receta versionada en el repositorio. La prueba ahora
usa el digest oficial de Compose. No requiere rebuild: si falta localmente,
`docker pull wordpress@sha256:fc50189…` obtiene exactamente esa imagen.

## Artefactos Mercado Pago

| Artefacto | SHA-256 | Procedencia |
|---|---|---|
| MP oficial 8.11.0 | `07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989` | ZIP oficial `woocommerce-mercadopago.8.11.0.zip`, fuera de Git |
| Candidato de indisponibilidad | `789cb8aa1ae8f83c331f965585aee4ce084e7485b02afdc3b6a7ce7fa5deddf0` | generado, no editado a mano |

Generación reproducible del candidato (el generador está en `main` tras #389):

```sh
python scripts/patch_mp_admin_outage.py \
  <ruta>/woocommerce-mercadopago.8.11.0.zip \
  <ruta-nueva>/mp-admin-outage-canonical.zip
# salida esperada:
# quarantined_candidate_sha256=789cb8aa1ae8f83c331f965585aee4ce084e7485b02afdc3b6a7ce7fa5deddf0
```

El generador exige el SHA oficial y contextos exactos, y produce un ZIP
determinista. Solo cambian tres PHP (`Seller.php`, `AbstractGateway.php`,
`IntegrationWebhook.php`); la prueba compara todas las entradas del ZIP.

## WooCommerce

`woocommerce.zip` usado en el ensayo:
SHA-256 `1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09`,
versión 11.3.1. Es el fixture local ya usado por BCI; no se versiona.

## Ejecución exacta

En WSL, desde la raíz del worktree limpio, bajo un cupo del Developer Toolkit
(`SlotManager.acquire`, o `dev_slot.py run` cuando su regresión de CLI esté
corregida):

```sh
BAKATA_ADAPTER_DOCKER_TEST=1 \
BAKATA_MP_ZIP=<ruta>/woocommerce-mercadopago-8.11.0.zip \
BAKATA_MP_CANDIDATE_ZIP=<ruta>/mp-admin-outage-canonical.zip \
BAKATA_WOO_ZIP=<ruta>/woocommerce.zip \
python3 scripts/test_runtime_adapter_docker.py
```

La prueba crea únicamente recursos exclusivos
`bakata-sbx-<id>-prod-*`, red interna, sin puertos publicados, imágenes locales
sin pull, contraseñas sintéticas aleatorias y ningún proveedor. No usa PROD ni
TEST.

## Evidencia del ensayo conjunto WP/Woo/DB

Resultado final: **1/1 aprobado, 86.690 s** (el caso padre opt-in aparece
skipped). No es RTO de PROD.

```json
{"proof":"real-runtime-adapter-swap-recovery",
 "canonical_ids":["439e84450ab26f31e7e5958d2ace3dbe9ab5d99676e44f6cfad0ac1e60b22dbe",
 "2d0e71addaae154e892d24038383e45940548fbc9a5995fa04a349a7ea2142e2",
 "fa2f584dce79c6c4dad8b138d5e134b53354a9d7f93c18af6bc434ab2056aca8",
 "fa2f584dce79c6c4dad8b138d5e134b53354a9d7f93c18af6bc434ab2056aca8"],
 "distinct":3,"official_seller_sha256":"28daf398d0d7f5bb84f2a2ae0b734b6931fa1c14c3a5ed53d58e2b636774a8cf",
 "commercial_data_marker":"preserved","database_container_replaced":false,
 "production_activation":false}
```

Comprobado: WP y MariaDB reales, WooCommerce 11.3.1 activo antes y después,
MP oficial → candidato → oficial, reinicio por recreación, mounts efectivos por
inventario, HTTP/DB, interrupción y recuperación exacta. Los binds de MP se
traducen en Docker Desktop; la identidad se ancla por label de sandbox y se
verifica además por bytes. En un host Linux de PROD se exige la ruta directa.

## Límites

No certifica pagos/webhooks reales, Dropi, envío de pedidos, migraciones
comerciales ni activación. La aceptación A1/A2 y la ventana del operador siguen
pendientes. `deploy_enabled=false`, Intelligence `activation=false`, TEST
intacto.
