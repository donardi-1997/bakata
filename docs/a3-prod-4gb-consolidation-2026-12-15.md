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
   (10 MB × 3) y `live-restore: true`, validado con `dockerd --validate`. Surte
   efecto en el próximo reinicio de Docker, que es el que queda pendiente (A).

Evidencia SSM principal: `4408ef1a` (storage), `520e9f14` (host), `0344dbad`
(locks), `67a7b48d` (commerce baseline).

## 5. Pendiente de autorización del operador

| # | Acción | Motivo / riesgo |
| --- | --- | --- |
| ~~A~~ | ~~Ventana Docker/containerd + log rotation~~ | **Ejecutado 2026-12-15** (ver §9) |
| ~~B~~ | ~~Reboot coordinado~~ | **Ejecutado y validado dos veces** (ver §9) |
| C | Firewall del host (UFW) | UFW está inactivo; hoy la única capa es el firewall Lightsail (80/443 mundo, 22 solo IP del operador + lightsail-connect) |
| D | Rebinding IAM de Control (`HostWriter`/`HostAssume`) al nodo `mi-00a0a0f9c8820db5c` | Sin esto, la evidencia local no puede publicarse a S3 |
| E | Escritura S3 desde el host para backups automáticos | Hoy la subida off-host se hace desde la workstation (`infra/prod4gb/push-backup-offhost.ps1`) |
| F | DNS `qa.bakata.store` | Apunta al host QA eliminado; requiere acceso en Spaceship |
| G | Limpieza de residuos | 3 contenedores detenidos, 2 volúmenes antiguos, 2 imágenes colgantes (1,65 GB), kernel 7.0.0-1014-aws, registros SSM obsoletos y 3 activaciones expiradas |
| H | Retención de snapshots Lightsail | 3 × 60 GB ≈ USD 9/mes; QA retirado no aporta recuperación actual |
| I | Límites PHP (128M memoria, 2M upload) si Intelligence los requiere | Requiere recreación del contenedor WordPress |

## 6. Costes

Presupuesto `bakata-total-monthly`: USD 30; gasto de diciembre hasta la fecha
USD 11,94 (parcial). Presupuesto `bakata-research-synthetic-budget`: USD 10
con gasto observado USD 16,98 (excedido). Componentes conocidos: Lightsail
USD 24/mes, snapshots ~USD 9/mes, S3 ~USD 1/mes para 962 MB, más otros
servicios de la cuenta. La suma puede superar el presupuesto total; la
decisión de retención de snapshots (H) es el ahorro principal propuesto.
No se consultó Cost Explorer para evitar cargos de API adicionales.

## 7. Riesgos residuales

- Los backups programados son locales hasta que se autorice (E); existe la
  copia off-host verificada del 2026-12-15.
- El repositorio aún fija la identidad del host anterior en
  `scripts/bakata_ops_targets.py`, `infra/ops-control/*` (observadores,
  bindings, colectores) y sus tests. La reconciliación de código debe ser un
  bloque propio con Full CI; no se reescribieron esos valores aquí.
- No hay alarmas Lightsail. Existen los temas SNS `bakata-budget-alerts` (con
  suscripción email del operador) y `bakata-dev-backup-alerts` (sin
  suscriptores); las alarmas CloudWatch existentes no tienen acciones. Falta
  cablear una alarma de backup/servidor a un destino con suscriptor (cambio de
  AWS pendiente de autorización) y el rebinding IAM del colector (D).

## 8. Validación local

`python scripts/bci.py fast`: 53 PASS, 5 SKIP, 1 FAIL. El único fallo es
`test_bci_commerce_proxy::test_dns_worker_does_not_refresh_if_listener_bind_fails`
por `faulthandler.register` (POSIX-only) en Windows; es una limitación de
plataforma preexistente, no causada por este bloque (solo añade documentos y
archivos en `infra/prod4gb/`).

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


