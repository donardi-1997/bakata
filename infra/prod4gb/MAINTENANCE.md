# Ventana de mantenimiento PROD 4 GB

> **Histórico.** Se ejecutó el 2026-12-15: `docs/a3-prod-4gb-consolidation-2026-12-15.md`, sección 5. Sirve de modelo para la próxima ventana.

Pendiente de autorización del operador. No ejecutar sin ventana coordinada con
A1/A2 (capturas y despliegues) y confirmación de Ardi.

## Alcance

1. Actualizar Docker/containerd retenidos (`docker-ce`, `docker-ce-cli`,
   `containerd.io` a 29.10.2 / 2.4.3) y aplicar `daemon.json` (rotación de logs,
   `live-restore`).
2. Validar recuperación tras reboot: contenedores `unless-stopped` y
   `bakata-wp-proxy.service` permanente.

## Precondiciones

- Copia off-host verificada y reciente (`push-backup-offhost.ps1`).
- Sin captura ni despliegue en curso (confirmación A1/A2 en BAB).
- Ventana anunciada; sin otras mutaciones concurrentes.

## Secuencia

```sh
# 1. backup fresco + subida off-host desde la workstation
sudo systemctl start bakata-prod-backup.service
# workstation: .\infra\prod4gb\push-backup-offhost.ps1

# 2. actualizar Docker (corta ~1-2 min: sin live-restore activo todavía)
sudo apt-mark unhold docker-ce docker-ce-cli containerd.io
sudo apt-get update
sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y docker-ce docker-ce-cli containerd.io
sudo systemctl status docker containerd --no-pager
sudo docker ps

# 3. reinicio coordinado (carga systemd actualizado y valida recuperación)
sudo systemctl reboot
```

## Validación posterior

```sh
hostname; uptime
sudo docker ps                     # wp + db Up
systemctl is-active nginx docker bakata-wp-proxy
systemctl list-timers bakata-prod-* --no-pager
curl -sS -o /dev/null -w '%{http_code}\n' https://bakata.store/
sudo docker exec bakata-cutover-db healthcheck.sh --connect --innodb_initialized
sudo systemctl start bakata-prod-health.service && sudo cat /var/lib/bakata/status/current.json
```

Criterio de éxito: sitio 200, ambos contenedores y proxy activos, timers
programados, sin OOM, y `docker version` con la versión nueva.

## Rollback

- Si Docker no arranca: `sudo apt-get install -y docker-ce=5:29.1.3-1~ubuntu.24.04~noble docker-ce-cli=5:29.1.3-1~ubuntu.24.04~noble containerd.io=2.2.1-1~ubuntu.24.04~noble`
  (versiones antes instaladas), `sudo systemctl start docker`, `sudo docker start bakata-cutover-db bakata-cutover-wp`.
- Si el proxy permanente no arranca: `sudo systemctl start cutover-wp-proxy.service` como reemplazo transitorio (misma semántica).
- Si el sitio no responde: restaurar desde la copia off-host sólo con el runbook
  de recuperación y autorización explícita; no restaurar la BD sobre la tienda
  activa sin reconciliación.
