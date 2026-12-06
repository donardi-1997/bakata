# Production reader preparation — 2026-12-06

## Verified changes
- Production Lightsail instance currently named bakata-dev-2gb, us-east-1.
- Snapshot bakata-prod-pre-reader-20261206 requested; verify available before installing anything.
- Public SSH restricted to the existing administrative /32 and Lightsail Connect. HTTP/HTTPS unchanged. SSM access verified after the change.
- Temporary two-bridge isolated network probe passed on the actual production Docker daemon (SSM command 16aa748a-edef-428f-a46d-5594603b9246). No IPv4 default route, usable IPv6 default route, metadata or host TCP connectivity, or cross-bridge TCP connection. No supplier traffic. Temporary container and networks removed; subsequent inventory confirmed absence. This was a minimal probe, not a live-proxy approval.
- Production WordPress and MariaDB healthy, Nginx active; local WordPress endpoint responded 301 as before. QA unchanged.

## Resource envelope
Production measured roughly 1095 MiB available RAM (1905 MiB total); 49 GB disk free.
Existing maximum 1728 MiB plus 256 MiB reserved for the storefront cannot fit.
The standard service now refuses insufficient available memory before claiming a run.
The hosted compact synthetic profile proposes 384 MiB database, 320 MiB worker,
64 MiB proxy, no additional container swap, and 256 MiB host reserve (1024 MiB
available required). The compact profile is NOT live approval. The complete
three-page synthetic rehearsal must pass at these exact caps. No production
runtime limits or store container settings changed. Actual production pressure
and availability must be rechecked before a bounded synthetic rehearsal.

## Remaining blockers
- Snapshot must be available; a snapshot alone does not prove application-level restore.
- Compact candidate must pass CI and be integrated into a reviewed production
  provisioning path; the existing one-shot service still uses standard limits.
- Build/pin exact worker and proxy images; verify actual host firewall for the
  live egress path, bounded watchdog and systemd lifecycle; no service install yet.
- No approved real credential in Secrets Manager under bakata/ in us-east-1.
  Provision via an authorized secure channel, never in Git, chat, or SSM command text.
- Full production synthetic rehearsal before any real provider request.
