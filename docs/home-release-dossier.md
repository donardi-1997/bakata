# Expediente: llevar el home a producción

> **Histórico.** El home se desplegó el 2026-12-25 y la tienda está en vitrina: [production.md](production.md). El procedimiento quedó en la skill `bakata-prod-deploy`.

Actualizado el 2026-12-24. Usa el procedimiento de `docs/ssh-deploy-procedure.md`, que desplegó en producción el 21 de diciembre (`50911537517`, `50919379332`, `50925542188`) y el 24 (`51581463764`, imágenes privadas, PR #830). No crea un mecanismo nuevo.

**Estado:** producción corre `08e8b7de`. El home, la lista de productos corregida (PR #832) y el temporizador **todavía no** están desplegados.

## 1. Por qué el registro dice `not-configured`

`scripts/bakata_ops_targets.py` guarda `activation="not-configured"` como **literal de planificación**: ese planificador nunca autoriza y siempre responde NO-GO. No describe el servidor. La activación real existe y funciona:

1. El release compuesto se prepara en `/srv/bakata/releases/<sha>-<digest>`.
2. `/usr/local/sbin/bakata-prod-release` llama al ejecutor, que exige respaldo y política de migración, toma el candado y cambia `current` de forma atómica.
3. `scripts/bakata_prod_runtime_adapter.py` **recrea** el contenedor de WordPress con los montajes del release nuevo. Mover `current` o reiniciar el contenedor no basta, porque sus montajes son rutas fijas.
4. Si la comprobación falla, restaura el release anterior.

No hace falta cambiar ese literal para desplegar.

## 2. Qué se conserva

| Elemento | Cómo |
|---|---|
| Base de datos | El adaptador no toca `bakata-cutover-db` ni su volumen |
| `uploads`, `wp-config.php`, mu-plugins | Viven en el volumen `bakata-cutover-wp-data-v1`; se monta el mismo y se valida por nombre |
| Configuración comercial | Está en la base de datos y en `wp-config.php` |
| Proxy comercial y egreso | Misma red interna, dirección y PKI de solo lectura; no se publica ningún puerto |
| Variables de entorno | Se copian del contenedor vigente sin mostrarlas |

El adaptador rechaza la operación si encuentra un montaje, puerto, privilegio o red que no espera (`_validate`).

## 3. Candidatos y orden

| Rama | Contenido | Datos |
|---|---|---|
| `fix/ops-preflight-rolled-back` | Tras un rollback, el preflight de la vía SSM se detiene con `journal-rollback-unverified`. La vía SSH no lo usa | `no-data-change` |
| `ops/wp-cron-host-timer` | Temporizador de WP-Cron y este expediente | Unidad del host, no viaja en el release |
| `review/home-01` … `05` | Home. 01 y 05 contienen solo `ci.yml` y su digest | `no-data-change` |

Los dos primeros son independientes. Los del home van en orden. Entre los PRs, `ci.yml` solo corre en los que apuntan a `main` (o a la rama de auditoría de integración), así que 02–05 **no tendrán `checks` mientras apunten al anterior**: tras cada merge, reapuntar el siguiente a `main` y esperar su `checks`. No desplegar desde un corte intermedio. Full CI se exige sobre el SHA final de `main`.

## 4. Cambio manual que producción ya tiene

El 2026-12-23 la dueña agregó `define( "DISABLE_WP_CRON", true );` en la línea 133 de `wp-config.php` (volumen), para que Dropify pudiera importar borradores (rechazo D13).

- **Efecto pendiente:** el temporizador instalado (`bakata-action-scheduler`) solo atiende Action Scheduler. Las tareas propias de WP-Cron quedaron sin ejecutor, entre ellas las retenciones de datos de analítica y WhatsApp. El sondeo de Mercado Pago de Bakatá no se ve afectado: solo se programa en QA (`MercadoPagoWebhookRuntime::enabled()`).
- **Antes de abrir la tienda:** instalar `infra/prod4gb/bakata-wp-cron.{service,timer}`. Falta `systemd-analyze verify` en el servidor.
- **No ejecutar `wp-cron.php` a secas.** En las pruebas, WP-Cron actualizó WordPress solo de 7.1.5 a 7.2 y dejó el admin en la pantalla de actualización. La unidad define `AUTOMATIC_UPDATER_DISABLED` y además quita el evento de actualización, así que la versión no cambia aunque la 7.2 esté ofrecida. También deja la cola de Action Scheduler a su propio temporizador. Conviene además comprobar esa constante en `wp-config.php`: `docs/prod-recovery-two-environments.md:89-91` la da por activa, pero el 2026-12-23 una búsqueda de `DISALLOW` en el archivo vigente no devolvió nada.
- **Respaldo con secretos:** `/root/wp-config.php.bak-20261223`. Borrarlo cuando ya no haga falta.

## 5. Procedimiento de despliegue

Requiere autorización expresa de la dueña para el SHA exacto. Un solo canal a la vez.

1. SHA de 40 caracteres en `main` con `ci.yml` verde para ese SHA.
2. Preparar el release compuesto en una carpeta privada (`/srv/bakata/bakata-release-stage-*`, modo 0700) y mover a `releases` solo el resultado. Así queda **un solo** directorio para el SHA; con dos, el ejecutor responde `release-selection-ambiguous`. Anotar su digest de 64 caracteres.
3. Respaldo de **menos de 24 horas** en `/var/backups/bakata-prod-candidate`, hecho con `scripts/bakata_prod_backup.py` (detiene WordPress; las veces anteriores, unos 9 s). No viaja en el paquete instalado del servidor: el 24 de diciembre se subió junto con el release y se ejecutó desde `/root/bakata-08e8b7de/tools`. El respaldo diario `bakata-prod-backup` **no sirve** para esto: guarda en otra carpeta y el ejecutor respondería `no-backup`.
4. Fijar `/etc/bakata/migration-policy.json` al digest del release que se va a activar, con política `no-data-change` y su evidencia.
5. Encender el runner propio (`owner-pc`, `C:\actions-runner\run.cmd`) y comprobar que figure en línea. Se apaga al cerrar la sesión.
6. Anotar el estado previo (sección 6) y despachar:

```bash
gh workflow run deploy-release-ssh.yml --ref main -f operation=deploy \
  -f environment=production -f sha=<SHA> -f release_digest=<DIGEST> -f confirm=production
```

Si queda bloqueado (`operations-lock-busy`, por ejemplo), leer el motivo. No reintentar a ciegas.

## 6. Validación

Solo lectura. Guardar la salida **antes** y **después**, y comparar.

```bash
readlink -f /srv/bakata/current
sudo docker inspect bakata-cutover-wp --format '{{range .Mounts}}{{.Type}} {{.Name}} {{.Source}} -> {{.Destination}} rw={{.RW}}{{println}}{{end}}'
sudo docker inspect bakata-cutover-db --format '{{.Id}} {{range .Mounts}}{{.Name}} {{end}}'
sudo docker exec bakata-cutover-wp sh -c 'sha256sum wp-config.php; find wp-content/uploads -type f | wc -l; ls wp-content/mu-plugins'
curl -s -o /dev/null -w '%{http_code}\n' https://bakata.store/
curl -s -o /dev/null -w '%{http_code}\n' https://bakata.store/wp-login.php
curl -s -o /dev/null -w '%{http_code}\n' https://bakata.store/wp-content/uploads/x.jpg
systemctl list-timers 'bakata-*' --no-pager
```

| Comprobación | Esperado |
|---|---|
| Montajes de tema y Core | Apuntan al release nuevo, `rw=false` |
| Id y volumen de la base de datos; hash de `wp-config.php`; lista de mu-plugins | Idénticos a los de antes |
| Archivos en `uploads` | Igual o mayor |
| Portada, login, upload directo | 200, 200 y 503 |
| Admin → Productos | Las miniaturas cargan desde `index.php?bakata_private_media=…` |
| Esa URL en ventana privada | Pide iniciar sesión, sin imagen |
| Lectura por el proxy comercial | Dropify lista productos y Mercado Pago sigue conectado |

El home nuevo **no** lo verá el público: la portada sigue siendo el prelaunch estático.

## 7. Rollback

- **Automático:** si falla la comprobación, el ejecutor restaura el release anterior y lo deja como `rolled-back`. No hay que hacer nada más que verificar. Si queda en `reconciliation-required`, **detenerse**: no revertir ni desplegar hasta reconciliar con el agente de producción.
- **Pedido después de un despliegue exitoso:** es otra activación, con los mismos requisitos. El release vigente es `08e8b7dee030eadcf0c785754f3a8ab8a7f64b23`, digest `f9b4592052cc0ea126b7d019f99a81e7722480e25b0800aba4f16f5beb650238`. La política del anterior (`d1b935a2`) está guardada en `/root/bakata-rollback-08e8b7de/migration-policy.json`.
  1. El directorio del release anterior sigue en `/srv/bakata/releases`. No borrarlo.
  2. Existe un respaldo de menos de 24 horas.
  3. **Volver a fijar la política de migración al digest anterior.** Sin este paso el ejecutor responde `migration-policy-unverified` y no se puede volver atrás.
  4. El registro del despliegue anterior no venció: GitHub lo guarda 90 días.

```bash
gh workflow run deploy-release-ssh.yml --ref main -f operation=revert \
  -f environment=production -f sha=<SHA_DESPLEGADO> -f base_sha=<SHA_ANTERIOR> -f confirm=production
```

Conviene dejar preparado el archivo de política del release anterior **antes** de desplegar.

Repetir la sección 6. El rollback cambia código, no datos: nunca restaura la base de datos ni `uploads`.

## 8. Autorizaciones que faltan

| # | Quién | Qué |
|---|---|---|
| 1 | Dueña | Despliegue del SHA final del home, con Full CI verde |
| 2 | Dueña y agente de producción | Instalar el temporizador de WP-Cron |
| 3 | Dueña | Publicar productos y retirar el «Próximamente»: decisiones comerciales aparte |

## 9. Para el agente responsable de producción

- El 2026-12-24 se desplegó `08e8b7de` (corrida `51581463764`, `succeeded`, respaldo `backup-20261224T120445Z`, WordPress detenido 9,8 s).
- No se modificaron el ejecutor, el adaptador, el workflow SSH ni los manifiestos de paquete.
- El cambio de `wp-config.php` de la sección 4 se hizo a mano y no está en su registro.
- L114 anotaba que el refresco de borradores de Dropi no corría porque `DISABLE_WP_CRON` no estaba definido: ahora lo está.
- Pendiente suyo: que `infra/ops-control/prod_staging_observe.py` informe `recovery_scope`, para que el preflight distinga un rollback verificado. Exige registrar una versión nueva del documento SSM, por eso no se tocó.
- Falta su confirmación de que no hay ventana, ensayo C8 ni despliegue en curso. No había ninguna sesión suya anunciada el 2026-12-23.
