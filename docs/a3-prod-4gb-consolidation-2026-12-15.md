# A3 — Consolidación PROD 4 GB (2026-12-15)

Estado: auditoría read-only completada y acciones no disruptivas aplicadas.
Pendiente de autorización: ventana de reinicio Docker/reboot, firewall, IAM,
DNS y eliminación de residuos.

## 1. Inventario vigente (solo PROD)

| Dato | Valor observado |
| --- | --- |
| Cuenta / región | 765761474007 / us-east-1 |
| Instancia Lightsail | `bakata-prod-4gb`, `medium_3_0`: 4 GB RAM, 2 vCPU, 80 GB SSD, 4 TB transferencia, USD 24/mes |
| SO / kernel | Ubuntu 24.04.5 LTS / 7.0.0-1021-aws |
| IP pública | 98.86.5.107 (IP estática de nombre histórico `bakata-dev-ip`) |
| IP privada | 172.26.7.217 |
| Nodo SSM | `mi-00a0a0f9c8820db5c` (Online) |
| Creada | 2026-12-12 |

No hay otras instancias Lightsail: Dev y QA fueron eliminadas. No hay TEST.
No hay discos, balanceadores, distribuciones ni dominios Lightsail. Hay tres
snapshots manuales (`bakata-qa-recovery-20261203-1445z`,
`bakata-qa-pre-retirement-20261212`, `bakata-prod-pre-c1-20261212`) y ninguna
alarma ni snapshot automático. La entidad SSM de `bakata-prod-2gb`
(`mi-071156ed6317fad48`, 172.26.0.229), la de QA y una tercera aparecen
`ConnectionLost`: son registros obsoletos de hosts eliminados.

Dependencias obsoletas detectadas: asociación SSM
`bakata-candidate-host-evidence-30m` (Failed, apunta a `mi-071156ed6317fad48`),
tres activaciones SSM expiradas y el registro DNS `qa.bakata.store` →
34.197.184.42 (host QA eliminado; DNS en Spaceship, no AWS).

## 2. Runtime de la tienda

| Componente | Versión observada |
| --- | --- |
| WordPress | 7.1.5 (`wp_version`; source_commit 389985347c93658fc083a8c86bd67904b5294eac) |
| PHP | 8.3.37 (imagen WordPress fijada por digest) |
| MariaDB | 11.4.14 (imagen fijada por digest) |
| Nginx | 1.24.0 (Ubuntu) |
| Docker / containerd / Compose | 29.1.3 / 2.2.1 / 2.40.3 |
| WooCommerce | 11.3.1 |
| Dropi | 4.7.3 |
| Mercado Pago | 8.11.0 |
| Bakatá Core | 0.8.0 |
| Certificado TLS | `bakata.store` + `www`, válido hasta 2027-03-15 (89 días), renovación por certbot.timer |

Contenedores activos: `bakata-cutover-wp` y `bakata-cutover-db`; quedan tres
contenedores detenidos de la migración. HPOS está habilitado y sus tablas
creadas. Baseline de preapertura: 1 usuario, 0 pedidos, 6 productos, 37 posts,
BD `bakata` de 10,8 MB / 72 tablas, uploads 11 MB (66 archivos).

La captura existente sobrevivió a la migración: `wp_bakata_visible_catalog`
tiene 6154 filas, la sesión piloto registra 606 páginas / 6060 ids y las tablas
de investigación observada están presentes. A1 puede continuar el diagnóstico
en la ventana acordada.

## 3. Recursos y capacidad

- Memoria 3832 MB, ~2700 MB disponibles con la tienda en reposo; sin OOM.
- Disco 77 GB con 13 % usado (67 GB libres).
- CPU Lightsail (7 días, media diaria < 1 %; máximo 49 % durante la migración).
- Carga < 0,5; PSI de memoria/IO bajo; CPU 2 vCPU.
- Margen para Intelligence: queda espacio de RAM razonable para contenedores
  ligeros, pero no existe un presupuesto medido durante capturas reales. Debe
  medirse en la ventana acordada con A1 antes de fijar límites por contenedor.
- Se añadió swap de 2 GB con `vm.swappiness=10` como red de seguridad.

## 4. Acciones aplicadas (no disruptivas)

1. **Copia off-host verificada** (2026-12-15T02:49Z): volcado consistente de BD
   y archivos WP, `MANIFEST.sha256`
   (`288b62c8…e46e19 database.sql.gz`, `a84f59d8…b81b9c wordpress.tar.gz`),
   subida a `s3://bakata-dev-backups-765761474007-us-east-1/prod4gb/backup-20261215T024939Z/`
   y verificación de ida y vuelta (hash idéntico tras descarga). Copia canónica
   en el host en `/var/lib/bakata/cutover-backup/20261215T024939Z` (root 0700).
2. **Política de reinicio** `unless-stopped` en ambos contenedores.
3. **`bakata-wp-proxy.service` permanente** (resuelve la IP del contenedor al
   arrancar), habilitado en lugar de la unidad transitoria `cutover-wp-proxy`.
4. **Actualizaciones**: 31 paquetes, incluidos los parches de seguridad de
   nginx y libarchive, systemd, gnupg, snapd y tmux. Se retuvieron
   `docker-ce`, `docker-ce-cli` y `containerd.io` (requieren reinicio coordinado).
5. **Backup programado**: `bakata-prod-backup.timer` diario 08:30 UTC; primera
   ejecución `backup-20261215T025749Z` (72 tablas, 11852 archivos,
   `SHA256SUMS` + `receipt.json`). **Restore drill PASS**: importación en
   MariaDB desechable `--network none`, 72 tablas, 676 filas de opciones,
   `siteurl=https://bakata.store`, contenedor y temporales eliminados.
6. **Evidencia para Control**: `bakata-prod-health.timer` cada 5 min genera
   `/var/lib/bakata/status/host-evidence.json` con el contrato existente
   `bakata-control-host-v1` (≤2048 bytes) y `current.json`
   (`bakata-prod-health-v1`: CPU, memoria, disco, servicios, containers,
   WordPress, MariaDB, gateway, backup, certificado, OOM).
7. **Swap** de 2 GB persistente en `/etc/fstab` + `60-bakata-swap.conf`.
8. **Clave SSH**: la huella ED25519 nueva (`SHA256:9JM9BqKAhO1NDg5EysCQzZtdIRyQUYuksOibvCf38JI`)
   se verificó por el canal SSM antes de actualizar `known_hosts` local.
9. **Preparación de Docker**: `/etc/docker/daemon.json` con rotación de logs
   (10 MB × 3) y `live-restore: true`, validado con `dockerd --validate`.
   Aplicado junto con Docker 29.10.2 en §9.

Evidencia SSM principal: `4408ef1a` (storage), `520e9f14` (host), `0344dbad`
(locks), `67a7b48d` (commerce baseline).

## 5. Pendiente de autorización del operador

| # | Acción | Motivo / riesgo |
| --- | --- | --- |
| ~~A~~ | ~~Ventana Docker/containerd + log rotation~~ | **Ejecutado 2026-12-15** (ver §9) |
| ~~B~~ | ~~Reboot coordinado~~ | **Ejecutado y validado dos veces** (ver §9) |
| ~~C~~ | ~~Firewall del host (UFW)~~ | **Ejecutado 2026-12-15** (ver §10) |
| ~~D~~ | ~~Rebinding IAM de Control al nodo `mi-00a0a0f9c8820db5c`~~ | **Ejecutado 2026-12-15** (ver §10); el despliegue del colector sigue en A2 |
| E | Escritura S3 desde el host para backups automáticos | Hoy la subida off-host se hace desde la workstation (`infra/prod4gb/push-backup-offhost.ps1`) |
| F | DNS `qa.bakata.store` | Apunta al host QA eliminado; requiere acceso en Spaceship (paso manual) |
| ~~G~~ | ~~Limpieza de residuos~~ | **Parcial**: registros SSM, asociación y activaciones eliminados; contenedores/volúmenes/imágenes de la migración se conservan como recuperación (coste 0) y el kernel anterior como rollback |
| ~~H~~ | ~~Retención de snapshots Lightsail~~ | **Ejecutado**: retirados los dos de QA; queda `bakata-prod-pre-c1-20261212` (≈ USD 3/mes) |
| I | Límites PHP (128M memoria, 2M upload) si Intelligence los requiere | Requiere recreación del contenedor WordPress |

## 6. Costes

Presupuesto `bakata-total-monthly`: USD 30; gasto de diciembre hasta la fecha
USD 11,94 (parcial). Presupuesto `bakata-research-synthetic-budget`: USD 10
con gasto observado USD 16,98 (excedido). Componentes conocidos: Lightsail
USD 24/mes, snapshot de PROD ~USD 3/mes (tras retirar los dos de QA), S3
~USD 1/mes para 962 MB, más otros servicios de la cuenta. No se consultó
Cost Explorer para evitar cargos de API adicionales.

## 7. Riesgos residuales

- Los backups programados son locales hasta que se autorice (E); existe la
  copia off-host verificada del 2026-12-15.
- La identidad del host anterior en el repositorio se rebindeó en `5f221369`
  (PR #672, Full CI PASS). El despliegue del colector de Control con esa
  plantilla corresponde a A2.
- No hay alarmas Lightsail. Existen los temas SNS `bakata-budget-alerts` (con
  suscripción email del operador) y `bakata-dev-backup-alerts` (sin
  suscriptores); las alarmas CloudWatch existentes no tienen acciones. Falta
  cablear una alarma de backup/servidor a un destino con suscriptor.

## 8. Validación local

`python scripts/bci.py fast`: 53 PASS, 5 SKIP, 1 FAIL. El único fallo es
`test_bci_commerce_proxy::test_dns_worker_does_not_refresh_if_listener_bind_fails`
por `faulthandler.register` (POSIX-only) en Windows; es una limitación de
plataforma preexistente, no causada por este bloque.

Full CI del PR #672 sobre `5f221369`: **PASS**, 27 SUCCESS / 12 SKIPPED /
0 fallos, PR `MERGEABLE`.

## 9. Ventana de mantenimiento ejecutada (2026-12-15, 03:12–03:21 UTC)

Autorizada por el operador de 03:12 a 2026-12-16 12:00. Antes de empezar se
tomó `backup-20261215T031255Z` y se subió off-host con round-trip verificado
(`s3://…/prod4gb/backup-20261215T031255Z`). Aviso enviado a A1 y A2 por BAB.

Ejecutado:
- `docker-ce`/`docker-ce-cli` 29.10.2 y `containerd.io` 2.4.3; contenedores
  recuperados automáticamente por `unless-stopped`.
- Dos reboots validados de extremo a extremo (arranque en frío): contenedores
  Up, `bakata-wp-proxy.service` activo hacia `172.19.0.3:80`, 8080 → 301,
  `wp-login.php` 200, `wp-admin` 302, lock creado por tmpfiles, timers
  programados, health OK, sin unidades fallidas ni OOM, swap presente.

Correcciones descubiertas y aplicadas durante la ventana:
- El lock `/run/lock/bakata-candidate-ops.lock` no sobrevivía al reboot; se
  instaló el `infra/systemd/bakata-prod-ops.tmpfiles.conf` existente.
- El proxy permanente arrancaba antes que el contenedor; `ExecStartPre` ahora
  espera la IP y la persiste en `/run/bakata-wp-ip`. También se corrigió la
  expansión de `%s` de systemd que corrompía el valor.
- Se verificó que la portada pública es la página estática de preapertura; las
  rutas de WordPress (`/wp-admin/`, `/wp-login.php`) dependen del proxy y
  devolvían 502 mientras este apuntaba mal.

## 10. Operaciones autorizadas ejecutadas (2026-12-15, desde 03:50 UTC)

Autorización explícita del operador para el paquete pendiente. Copias de las
políticas anteriores conservadas en evidencia local antes de cada cambio.

- **IAM trust** `bakata-control-host-evidence`: `aws:userid` pasa de
  `…:mi-071156ed6317fad48` a `…:mi-00a0a0f9c8820db5c`. Verificado por
  `get-role`; el resto de la política no cambió.
- **IAM policy** `BakataReleaseProductionDeploy/FixedProductionDeployDocumentOnly`:
  el managed-instance apunta ahora al nodo nuevo y se eliminó el ARN EC2
  `i-04f32e2a1ed50a915` (confirmado inexistente; Lightsail no expone sus VMs a
  la API EC2). Verificado por `get-role-policy`.
- **SSM**: eliminada la asociación `bb7c1adc-7e52-4b66-a0aa-3cfba52cb16d`;
  desregistrados `mi-071156ed6317fad48`, `mi-0a10430256ad6f22d` y
  `mi-03c850e1e5e8f0cc5`; borradas las tres activaciones expiradas. Queda solo
  `mi-00a0a0f9c8820db5c` Online, sin asociaciones ni activaciones.
- **UFW** activo al arranque: deny incoming, allow outgoing, 22/80/443.
  Verificado tras el cambio: SSH OK, `https://bakata.store/` 200,
  `/wp-login.php` 200, proxy 8080 → 301, MariaDB sana, SSM Online. La red
  `bakata-cutover-net-v1` es `internal=true` por diseño, por lo que la ausencia
  de egress de los contenedores es previa a UFW y no un efecto del firewall.
- **Snapshots**: conservada la evidencia en `snapshots-before.json` y
  eliminados los dos snapshots de QA retirado; queda
  `bakata-prod-pre-c1-20261212` (≈ USD 3/mes frente a ~9).
- **Caché APT** limpiada (240 MB → 16 KB).
- Se conservan deliberadamente como recursos de recuperación (coste 0): los
  tres contenedores detenidos de la migración, sus dos volúmenes, las imágenes
  asociadas y el kernel 7.0.0-1014-aws como rollback.

Manual pendiente del operador: ninguno en DNS. Los registros TXT `_acme-chal`
heredados fueron eliminados en Spaceship tras la automatización webroot (§11).

## 11. Cierre operativo (actualización 2026-12-15 14:35 UTC)

- **Release desplegado**: `ed1de967…-33f05c09…` activo (`journal succeeded`,
  `backward-compatible`, previous `6208fdd5` como rollback). Verificación
  post-swap de A3: fingerprint de `CatalogProxy.php`
  `bf7f6ec7ed965734…` (versión dual corregida), `verify()` del adapter con
  contenido C1 como `www-data` OK, mounts RO del release + cliente commerce
  durables, redes `172.19.0.3` + `172.30.246.3`, servicios activos,
  login 200 / admin 302.
- **Gateway C1 dual** (`aa50c160` + fix CNAME `696269cb`): sets nft de Dropi
  (3 IPs) y Mercado Pago (8 IPs, cadena CNAME→ELB) poblados; health por
  proveedor OK. Evidencia live: credencial mala → 407 sin contacto con el
  origen; Dropi sin clave de integración → 401 `errno=0`; Mercado Pago
  `GET /users/me` → 403 `errno=0`. Validación autenticada del conector:
  `getCategories()` = 30 categorías como `www-data` administrador (sin error DNS).
- **Executor**: `default_smoke` corregido a `https://bakata.store/wp-login.php`
  (PR #700) e instalado en el host (paquete 18/18 OK, manifest `7641221e…`);
  `default_smoke()` en vivo sin excepción. Backup previo en
  `/var/backups/bakata-prod-candidate/pre-smokefix-20261215T142912Z`.
- **TLS automatizado**: renovación real con autenticador `webroot`
  (`/var/www/letsencrypt`, ya servido por nginx en puerto 80), certificado
  reemitido con expiración 2027-03-15, deploy hook `reload-nginx.sh` probado y
  `certbot.timer` programado. Ya no se usan TXT manuales `_acme-chal`.
- **Credenciales del observer**: el `amazon-ssm-agent` rota la sesión cada
  ~30 min y reescribe `/root/.aws/credentials` («Credentials ready»); el
  observer la usa por defecto y asume el rol escritor (900 s) en cada run.
  Sin trust cruzado hacia la cuenta de servicio Lightsail.
- **DNS**: `qa.bakata.store` y `dev.bakata.store` eliminados y verificados sin
  resolución; `bakata.store`/`www` → `98.86.5.107` (PROD 4 GB). Los dos TXT
  `_acme-chal` heredados fueron eliminados de la zona en Spaceship (la UI ya no
  los muestra); la resolución pública puede conservarlos en caché hasta el TTL
  (30 min).




