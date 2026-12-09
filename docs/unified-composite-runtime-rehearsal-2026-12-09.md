# Rehearsal unificado WP/Woo/DB y releases compuestas

Estado: aceptación técnica **aislada**, no instalación/activación de PROD.
No se contactaron proveedores ni se utilizaron datos o credenciales reales.

## Qué se unificó

`scripts/test_full_composite_wp_runtime.py` reutiliza el ejecutor de Control,
staging compuesto y helper de mounts existentes. Reemplaza la separación entre
las pruebas de MP/Woo admin (#389) y de mounts con Core/tema sintéticos (#392)
por una prueba con:

- BPR real construido por `bpr_qa_artifact.py` desde Git, verificado por hash y
  commit antes de usarlo; **no se monta el checkout mutable**.
- Bakatá Core y tema activados desde ese BPR, WP 7.1.5, Woo 11.3.1 y MariaDB.
- Dos releases compuestas desde el mismo base: MP oficial 8.11.0 y candidato
  de indisponibilidad. No se instala MP en el volumen writable.
- Mismo override de tres árboles read-only para WordPress y CLI. Se monta
  además el **mismo** archivo `runtime-manifest.json` read-only para verificar
  la identidad desde los consumidores, no otro manifiesto.
- Fuente efectiva contrastada con el namespace del daemon; la traducción de
  Docker Desktop solo se admite en ese daemon, junto con verificación de todos
  los bytes. En Linux no se permite sustituir una ruta arbitraria.
- Las 921 entradas de los árboles montados se verifican por hash/tamaño desde
  PHP en WordPress y CLI. Los archivos BPR no montados, como el dashboard
  opcional, no se declaran activos.

La gramática sigue siendo `bakata-composite-runtime-v1`. La configuración
infraestructura propuesta conserva su discriminador distinto. No hay otro
formato de release ni sistema de deploy.

## Datos exactos del ensayo aprobado

| Dato | Evidencia |
|---|---|
| BPR source commit | `72d8e83ea4ccd47454fb3b750eb4b2a96ae9c9fb` |
| BPR SHA-256 | `2873ab6eedad956f3817e4a76db0d4feb5c30a53f8e2dacf9bd5118c2728e816` |
| Archivos first-party | 154 |
| Runtime oficial | `23ee9c3ced711ef06a2eb4d55504ff558ea07a6ab9c9d1e8d81466a6c1141df1` |
| Runtime candidato | `0ec47d6b3641b5b7082838addfadd22943315d48d2fdcc3516985c4db728f6f0` |
| Archivos montados verificados por consumidor | 921 |
| WordPress recreados | 5 IDs distintos |
| Instancias CLI inspeccionadas | 26 |
| Resultado | 1/1 aprobado, 249.536 s |
| Log local | `%TEMP%/opencode/agent3-unified-runtime-final.log` |

IDs WP: `df2a235a…`, `99be422a…`, `2bd9ec8f…`, `96f8c940…`, `f7ca079e…`.
La duración es del ensayo completo local: **no es RTO ni downtime de PROD**.
El SHA BPR es el snapshot probado, no necesariamente HEAD futuro ni el
candidato comercial final. Ese SHA tuvo Full CI verificado en #392; no
transferir esa aprobación a otro SHA.

## Secuencia verificada

1. Red interna nueva, volúmenes WP/DB nuevos, cero puertos publicados.
   Credenciales sintéticas y contraseña aleatoria; barreras MU HTTP/mail/cron.
2. DB lista antes de WP; baseline MP oficial con Core/tema/Woo activados.
   CLI resuelve BasicBlock al gateway; todos los gateways MP siguen apagados.
3. Diagnóstico de credenciales con respuesta fixture 200: gateway admin 200.
   Al inyectar indisponibilidad: baseline oficial reproduce HTTP 500.
4. Snapshot real de DB y archivos de ese sandbox para el gate de backup local.
   Datos temporales quedan privados y se eliminan; no es backup remoto PROD.
5. `install()` con lock/marcador/journal y política `no-data-change` cambia el
   puntero de sandbox al candidato, recrea WP y verifica WP/CLI efectivos.
   Home, admin principal y gateway responden 200; el gateway avisa que no se
   confirmó el estado del proveedor.
6. Fallo posterior de smoke inyectado: el ejecutor vuelve al runtime oficial,
   recrea WP y verifica bytes/CLI/HTTP. Para el baseline oficial el smoke usa
   proveedor **simulado disponible**; volver al código oficial no soluciona su
   fallo ante indisponibilidad. No ocultar esa limitación al evaluar rollback.
7. Nueva transición con interrupción inyectada después de recrear el candidato:
   el marcador permanece y `recover()` bajo lock restaura/recrea el baseline.
   Solo después de verificar runtime y smoke se libera el marcador.
8. Schema versions, plugins/tema y cero pedidos coinciden con el baseline.
   MariaDB mantiene el mismo ID y volumen; no hay restauración de datos.
   Recibo: `recovery_scope=runtime-only`, `commercial_recovery_verified=false`.

El puntero es `current` en un scratch aislado: no se creó
`/srv/bakata/current` en PROD ni se ejecutó su wrapper. La interrupción es
inyectada en proceso, no una prueba de fallo eléctrico de PROD. Para
recuperación entre procesos se conserva el checkpoint anterior.

## Reproducción

Primero construir un BPR nuevo con el builder existente, fuera de Git:

```sh
python scripts/bpr_qa_artifact.py package \
  --repository-root . --commit <SHA-completo> --output <BPR.zip-nuevo>
```

Bajo un cupo común del toolkit, en POSIX, proporcionar:

```sh
BAKATA_FULL_COMPOSITE_TEST=1 \
BAKATA_BPR_ZIP=/ruta/BPR.zip \
BAKATA_BPR_SHA=<SHA256-del-BPR> \
BAKATA_BPR_COMMIT=<SHA-completo> \
BAKATA_MP_ZIP=/ruta/woocommerce-mercadopago.8.11.0.zip \
BAKATA_MP_CANDIDATE_ZIP=/ruta/mp-admin-outage-canonical.zip \
BAKATA_WOO_ZIP=/ruta/woocommerce.11.3.1.zip \
python3 scripts/test_full_composite_wp_runtime.py FullCompositeWordPress
```

Usa únicamente recursos propios `bakata-sbx-<id>-prod-*` y limpia solo esos
recursos. No toca el puerto 8080 ajeno. Preflight: 0 fallos; cupo común
adquirido/liberado. Caso pesado opt-in: el Full CI general no ejecuta
automáticamente este ensayo con ZIPs locales.

## Límites y revisión conjunta A1/A2

- Se usó inventario auxiliar vacío declarado para el ensayo. Los tres fonts
  ignorados del runtime histórico y otros assets externos deben incorporarse
  y verificarse en el candidato comercial; no se certifica diseño visual.
- Woo está en el volumen de datos, fijado por ZIP en el sandbox. No afirmar
  que el manifiesto compuesto ya cubre todas las dependencias instaladas.
  Definir con A1 la custodia de Woo/WP, versión DB y otros plugins.
- No hay Dropify real, productos comercializables, checkout/pagos de proveedor,
  firma/webhook real ni mensajes. Sus validaciones siguen pendientes.
- No se probaron migraciones en esta transición de MP. Las migraciones reales
  WP/Woo/HPOS y el peligro de perder deltas se verificaron por separado en #383;
  su política de no restaurar automáticamente PROD sigue vigente.
- Falta aceptación explícita A1/A2, empaquetado/identidad del adaptador instalado
  y una única ventana autorizada. Comentarios publicados no son aceptación.
- Mantener `deploy_enabled=false`, `activation=false`, PROD/TEST intactos.
  Este resultado reduce un bloqueo técnico, pero **NO-GO comercial** permanece.
