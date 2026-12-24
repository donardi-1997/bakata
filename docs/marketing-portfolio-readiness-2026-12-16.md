# Auditoría de preparación: portafolio de marketing — 2026-12-16

## Veredicto

**HOLD / no habilitado.** El contrato offline de publicación está implementado y
verificado con fixtures sintéticos, pero PROD no tiene instalada la unidad,
configurado el entorno ni montado el directorio de lectura. No se habilitó el
timer, no se publicó un portafolio real y no se inventaron experimentos,
costes ni resultados comerciales.

## Mapa del contrato

| Frontera | Contrato verificado |
| --- | --- |
| Selección confiable | `marketing_portfolio_publish.py:106-128` acepta `--ledger`, `--archive-ref`, `--reviews-directory`, `--experiments` y `--directory`. Las referencias son opacas, únicas y limitadas a 10; cada fuente debe existir como `review-<experiment_ref>.sqlite`. No acepta rutas desde WordPress ni escanea directorios. |
| Evaluación | `marketing_portfolio.py:25-79` lee el ledger y las revisiones en transacciones, exige el mismo archivo ICO, revisión aceptada y evidencia coincidente, y vuelve a comprobar la identidad del ledger antes de devolver la vista. |
| Salida | `marketing_portfolio.py:80-89` produce `schema=bakata-marketing-portfolio-v1`, `mode=offline-review`, moneda COP, cobertura seleccionada, `portfolio_totals=null`, motivo explícito de agregación bloqueada y los flags `source_authenticated`, `causality_verified`, `winner_declared`, `spend_authorized`, `execution_authorized`, `woo_mutation`, `ledger_mutation` y `comparative_winner_declared` en `false`; el tamaño máximo es 262144 bytes. |
| Publicación | `marketing_portfolio_publish.py:41-103` exige un directorio absoluto no enlazado, permisos privados, lock exclusivo, valida la vista anterior, escribe modo `0640`, hace `fsync` y reemplaza `portfolio.json` atómicamente. |
| Consumo WordPress | `MarketingPortfolioView.php:9-18` lee únicamente `/run/bakata-marketing-portfolio/portfolio.json`, con máximo 262144 bytes, edad máxima de 900 s y fecha UTC del archivo y de la publicación. `PrivatePublicationReader.php:18-42` rechaza enlaces simbólicos/duros, permisos inseguros, archivos futuros, truncados o vencidos. |
| Forma estricta | `MarketingPortfolioSnapshot.php:34-90` exige claves exactas, hashes SHA-256, fechas válidas, orden de experimentos, ratios reducidos, totales coherentes y `portfolio_sha256`. No permite flags de autenticación de fuente, causalidad, ganador, gasto, ejecución, mutación WooCommerce, mutación del ledger ni ganador comparativo en `true`. |
| Presentación | `MarketingPortfolioPanel.php:20-33,40-84` es solo lectura y requiere `manage_options`; muestra estados `missing`, `stale`, `invalid` y `fresh`, filtros por producto/canal/recomendación y la procedencia de cada revisión. |

## Reconciliación de rutas

No hay una discrepancia de contrato cuando se instala el overlay previsto:

1. El publicador escribe
   `/var/lib/bakata-marketing/portfolio-view/portfolio.json`
   (`infra/systemd/bakata-marketing-portfolio.service:13`).
2. `compose.marketing-portfolio.yaml:7-10` monta ese directorio como
   `/run/bakata-marketing-portfolio`, de solo lectura.
3. WordPress consume el archivo fijo dentro de ese montaje
   (`MarketingPortfolioView.php:9`).

La reconciliación depende de instalar ambos lados. Sin el overlay, publicar en
el directorio del host no hace visible el archivo a WordPress.

## Evidencia de PROD (solo lectura)

Consulta ejecutada contra el host actual:

```text
CURRENT=/srv/bakata/releases/5108ea31.../7f52a50f...
bakata-marketing-portfolio.timer: not-found / inactive
bakata-marketing-portfolio.service: Unit ... could not be found
/etc/bakata/marketing-portfolio.env: absent
/var/lib/bakata-marketing/private/portfolio: absent
/var/lib/bakata-marketing/portfolio-view: absent
/run/bakata-marketing-portfolio/portfolio.json: absent
```

La ausencia de `portfolio.json` solo prueba que el archivo (y por tanto el
contenido del montaje) no está presente; por sí sola no demuestra que el
directorio no esté montado. La afirmación «ni montado el directorio de lectura»
debe confirmarse con `findmnt /run/bakata-marketing-portfolio` (o `ls -ld`
dentro del contenedor) antes de darla por cierta.

Por tanto, el panel debe continuar mostrando honestamente
**«Publicación del portafolio no habilitada»**. No se debe activar
`BAKATA_MARKETING_PORTFOLIO_AUTO=1` antes de que exista una publicación fresca
y autorizada.

## Riesgos operativos y de 4 GB

- El servicio está limitado a `MemoryMax=256M`, `CPUQuota=25%`,
  `TasksMax=32` y `TimeoutStartSec=90`
  (`infra/systemd/bakata-marketing-portfolio.service:25-28`).
- `PrivateNetwork=true` y `RestrictAddressFamilies=AF_UNIX`
  (`:16,23`) mantienen la publicación offline.
- `WorkingDirectory=/home/ubuntu/bakata/services/intelligence` (`:12`) debe
  coincidir con el checkout instalado; no debe asumirse que el path de
  desarrollo existe en PROD.
- El directorio de salida debe ser propiedad del productor, con permisos de
  directorio compatibles con el grupo lector `www-data`; el archivo publicado
  es `0640`. Las bases de ledger/revisión nunca deben montarse en WordPress.
- La publicación selecciona hasta 10 experimentos y está acotada a 256 KiB;
  una selección demasiado grande falla cerradamente, conservando la vista
  anterior.
- El lector considera vencida una vista con más de 900 s o con día UTC
  diferente. Esto es intencional: no hay fallback a datos simulados ni
  garantía de frescura continua.

## Lista de activación futura (requiere autorización explícita)

### Precondiciones antes de habilitar

- **Directorio de trabajo:** confirmar que
  `/home/ubuntu/bakata/services/intelligence` existe en PROD o actualizar la
  unidad; smoke:
  `sudo -u bakata-ico /usr/bin/python3 -m intelligence.marketing_portfolio_publish --help`.
- **Propiedad y permisos:** el directorio de salida debe ser `2750` setgid con
  grupo `www-data` (como `docs/marketing-portfolio-publication.md:7`) o una ACL
  equivalente, porque el archivo se publica `0640` con grupo primario
  `bakata-ico`; verificar que el gid de `www-data` coincide entre host y
  contenedor.
- **Ledger y entorno:** `/var/lib/bakata-operational/private/experiments.sqlite`
  legible por `bakata-ico`; `/etc/bakata/marketing-portfolio.env` propiedad de
  `root` y modo `0600`.
- **Frescura:** el timer de 5 minutos solo mantiene la vista fresca dentro de la
  ventana de 900 s mientras el `as_of` del ledger sea el día UTC actual.

1. Confirmar `BAKATA_ICO_ARCHIVE_REF`, los experimentos revisados y su origen
   en el ledger; no crear referencias ficticias.
2. Crear/verificar, en el host, las carpetas privadas y de salida con
   propietarios, grupo y modos documentados; comprobar que cada revisión fue
   aceptada contra el mismo ledger.
3. Instalar el servicio/timer, el `EnvironmentFile` y el overlay de Compose;
   ejecutar `systemd-analyze verify` y `docker compose ... config --quiet`
   sin habilitar todavía el timer ni el flag de WordPress.
4. En una ventana autorizada, ejecutar una única publicación controlada y
   comprobar: `status=published`, `portfolio.json` regular no enlazado,
   modo `0640`, hash reproducible, flags `false`, revisión/ledger esperados,
   tamaño menor o igual a 256 KiB y frescura: `status=fresh`, edad menor de
   900 s y `as_of` igual al día UTC actual.
5. Montar la vista como solo lectura, establecer
   `BAKATA_MARKETING_PORTFOLIO_AUTO=1`, recrear únicamente WordPress en la
   ventana aprobada y acreditar en Browser/Playwright los estados poblado,
   filtros, ficha enlazada, móvil y consola sin errores.
6. Habilitar el timer solo después del smoke test; revisar que un fallo
   conserve la publicación anterior y que una selección distinta no se
   publique sin revisión/reset explícitos.
7. Para rollback, detener/deshabilitar el timer y retirar el overlay en una
   ventana autorizada; conservar ledger y bases de revisión privadas. Tras
   retirar el overlay, recrear WordPress: el contenedor anterior conserva el
   entorno y el montaje antiguos.

## Pruebas de contrato ejecutadas

En WSL/Ubuntu, sin PROD:

Contrato Python del publicador:

```text
PYTHONPATH=services/intelligence python3 -m unittest discover -s services/intelligence/tests -p 'test_marketing_portfolio*.py'
Ran 11 tests in 0.869s
OK
```

Contrato PHP cruzado con fixtures:

```text
BAKATA_CI_FIXTURES=1 python3 scripts/fixture-marketing-portfolio.py | php scripts/test-marketing-portfolio.php
Marketing portfolio contract passed
```

También pasan los tres `php -l` de
`MarketingPortfolioSnapshot.php`, `MarketingPortfolioView.php` y
`MarketingPortfolioPanel.php`. La ejecución nativa Windows de los tests Python
no es representativa porque `fcntl` solo está disponible en POSIX; por eso la
acreditación se realizó en WSL.
