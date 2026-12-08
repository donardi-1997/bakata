# Candidata de producción — evidencia y límites, 2026-12-08

**Estado: NO-GO para cambio de tráfico.** Destino nuevo `bakata-prod-2gb`,
SSM `mi-071156ed6317fad48`, cuenta `765761474007`, región `us-east-1`;
`bakata-dev-2gb` sigue siendo la producción comercial activa. QA no participa.
No mover IP, activar servicios comerciales ni corregir el marcador viejo.

## Restauración aislada P0

- STS: rol asumido en cuenta prevista. Lightsail: candidata `running`,
  privada `172.26.0.229`, sin IP estática, puertos públicos 80/443 cerrados;
  SSM online bajo `BakataProdSSMRole`. Orden de inspección
  `9a64034b-f9d4-42cd-a7fe-0551bcf04bce`: `sha256sum -c` pasó;
  ensayo previo apagado con red `none`, sin puertos, volumen con tablas de
  sistema únicamente. El ensayo previo se conserva sin modificaciones.
- `scripts/bakata_candidate_db_drill.py`: segunda restauración con volumen
  separado, red `none`, contraseña aleatoria creada en la candidata en archivo
  0600, event scheduler OFF; sin contenido SQL ni credenciales en resultados.
  Comando SSM `b2a563b8-d807-4247-af2b-1ae10f3dccca` terminó Success/0:
  importación 0, `mariadb-check` 0, 72 tablas, 14 con nombre WooCommerce,
  dos con patrón HPOS, un esquema de aplicación, lectura tras reinicio 0.
- Comando de verificación y limpieza
  `fa47714b-9dcb-4f22-a678-c973c6b02dea` Success/0: confirmó red `none`,
  imagen pinneada, scheduler OFF, 72 tablas y cuatro nombres de tablas HPOS
  esperados; eliminó *solo* el contenedor y volumen nuevos y escribió recibo
  durable root-only en
  `/var/lib/bakata/restore-staging/rehearsal-20261208/db-v2-restore-receipt.json`,
  SHA-256 `2f9bfa8ae916ff49f130433f6cbdc964f136a7d81753b24bc9ee4088a9358ad2`.
  Ninguna consulta leyó filas de pedidos ni mostró datos personales.
  La presencia de tablas **no acredita** el ajuste funcional HPOS de WC.
- No se concedió permiso IAM temporal nuevo. El contenedor y volumen v2
  quedaron retirados; permanecen el respaldo y los recursos v1 anteriores
  para diagnóstico. No registrar credenciales recuperadas en Git.

## Baseline de código P1

- Artefacto BPR reproducido en local desde el commit histórico
  `ee6bccce3425ece18f3a9e4f3415e0e05377e47c`: 144 archivos, digest
  `e7361c65693ba9567e7e0c6c729d8b52b81f3fa0d5c584c540369be74067b5af`.
  Incluye el plugin de dashboard *sin activarlo*. Su digest no incorpora
  los tres recursos auxiliares.
- Orden SSM `11b5f536-6ae0-475d-92e8-fb96c03db6b6` confirmó los hashes de
  `inter-italic.woff2` (`e564f652916db6c139570fefb9524a77c4d48f30c92928de9db19b6b5c7a262a`),
  `inter.woff2` (`693b77d4f32ee9b8bfc995589b5fad5e99adf2832738661f5402f9978429a8e3`)
  y `plus-jakarta-sans.woff2` (`49c62cf1fb70f225ea113361f0134a48858c3a7d0175173aa3e38a0c6c8539d2`)
  del árbol WordPress extraído; contrato separado y montaje explícito pendiente.
- `scripts/bakata_candidate_historical_stage.py` reconstruye desde dos
  commits fijados, valida hashes de las herramientas y digest del artefacto,
  publica mediante rename en `/srv/bakata/releases/<commit>-<digest>` y
  vuelve a verificar los bytes. No activa puntero, mounts ni servicios.
- Primer intento SSM `b6097261-43f2-42ca-bec6-e338d71436bf` bloqueado
  antes de construir el artefacto: se habían calculado hashes de herramientas
  sobre el checkout Windows CRLF y no sobre blobs Git LF. Inventario read-only
  `7b7a261d-8491-4f16-bb81-b2fb761ba7fe` constató repositorio fuente y
  directorio de herramientas vacío; ningún artefacto ni release publicada.
  Reanudación `166192a8-3ff1-42bc-8c4f-20f8df31974d` Success/0: 144
  archivos, digest esperado, verificación posterior al rename, `activated:false`.
- Orden `7c3a2219-37e6-4627-a04b-825662a84be9` Success/0: assets
  auxiliares publicados por separado, manifest SHA-256
  `5e626be625991b35e6092e53788282e06eebc9420e23dacdabba13ebbd03c48b`,
  tres archivos con permisos 0444 y directorio 0555, sin activar mounts.
- Inventario `8c3b1e22-a985-4187-b9ee-b669b41587ad`: la extracción
  aislada contiene WordPress completo, `wp-config.php`, directorios de
  plugins, temas y uploads. **No** reutilizar el `wp-config.php` extraído
  sin auditoría: podría contener secretos o endpoints comerciales.
- SSM `c7ee1078-de3c-4b30-94f6-10cac836531c` Success/0: 100 PHP del
  tema y Core sin errores de sintaxis usando la imagen WordPress fijada,
  `--network none`, filesystem read-only y contenedor efímero. No probó
  bootstrap de WP. Inspección `952004d6-7f32-4ff2-8714-c77268548158`:
  `wp-config.php` extraído usa variables Docker y contiene auth keys;
  **no se ha utilizado** para arrancar la candidata.
- Preflight `57e67ee1-9cc4-4ce3-b89b-cc30776f73fb` no concluyente por
  forma de invocar PHP mediante shell; red eliminada. Diagnóstico corregido
  `553221a1-3a3a-482c-b34d-4b26ec4c8668` confirmó red `internal`,
  intento HTTP bloqueado (`php -r` exit 0), sin proxy env, red eliminada.
  Esto no demuestra la ausencia de todos los canales comerciales dentro
  de WordPress: no arrancar la aplicación restaurada sin bloqueo y revisión.

## Gates pendientes

1. WP y MariaDB aislados con red interna y **sin egress comercial**, datos y
   configuración restaurados selectivamente; tests de HPOS, plugins, media,
   PHP, persistencia, reinicio y rollback sin órdenes ni webhooks reales.
   `scripts/bakata_candidate_wp_drill.py` prepara una prueba separada: red
   Docker `internal`, ningún puerto publicado, límites de memoria, MariaDB
   con scheduler apagado, usuario WP con privilegio `SELECT` únicamente,
   secretos y ocho salts nuevos en archivos root-only, WP cron/updaters/
   HTTP externo desactivados, sin reutilizar `wp-config.php` del respaldo.
   Verifica mounts absolutos del artefacto y de los tres fonts, copia solo
   WooCommerce, Mercado Pago, Dropi y uploads a un volumen nuevo, lee estado
   WP/tema/plugins/HPOS y reinicia servicios. Un fallo preserva volúmenes
   para diagnóstico y retira contenedores con credenciales; **no confundir
   ese ensayo con la instalación comercial ni un recibo de despliegue**.
2. Montar release concreta y los tres assets auxiliares en rutas absolutas
   no mutables; `create_host_path:false`; recrear WordPress/CLI porque Docker
   fija el bind mount en la creación del contenedor. Verificar mounts efectivos
   y contenido antes de escribir recibo de **instalación** durable. El recibo
   de staging no sirve como autorización ni como prueba de activación.
3. Configuración, datos, broker, PKI, Nginx/TLS, servicios y backups requieren
   auditoría selectiva; no copiar identidades de la máquina anterior. Mantener
   lectores y timers apagados hasta aceptación aislada.
4. Full CI exitoso para SHA exacto y prueba operativa de backup restaurable;
   sincronización final consistente sin duplicar pedidos, ventana, transferencia
   de IP y reversión verificadas. Requiere autorización **específica final**
   antes de transferir IP o habilitar tráfico.
