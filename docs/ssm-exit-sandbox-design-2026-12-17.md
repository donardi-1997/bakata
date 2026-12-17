# Sandbox aislado para acreditar «SSM-exit» — brief de diseño

Fecha: 2026-12-17 · Base de lectura: `origin/main` `0544ac06`
Estado: **solo diseño**. No se ejecutó AWS CLI, no se aprovisionó ningún recurso,
no se abrió SSH y no se modificó PROD.

> Nota de reconciliación: `docs/bakata-prod-4gb-migration.md` no existe en
> `origin/main`; el inventario vigente está en
> `docs/a3-prod-4gb-consolidation-2026-12-15.md` y
> `docs/bakata-control-postmigration-4gb-2026-12-15.md`. El repo documenta PROD
> como **Lightsail** `bakata-prod-4gb` `medium_3_0` (2 vCPU, 4 GB, 80 GB, IP
> estática), no como EC2+Elastic IP. Este brief usa una instancia EC2 temporal
> para poder modelar VPC/SG/EIP/instance profile, y señala la paridad Lightsail
> donde cambia la decisión.

## 1. ¿Reutilizar o dedicar?

| Opción existente | Qué sirve | Por qué no acredita SSM-exit |
| --- | --- | --- |
| Sandbox local Docker (`scripts/dev_sandbox.py`) | WordPress/MariaDB sintéticos, pruebas unitarias del protocolo del Host Agent, fixtures | No hay agente SSM, ni identidad STS/OIDC, ni instance metadata, ni SSH/consola de proveedor, ni firewall/VPC/EIP. Corre sobre la workstation, no sobre un host 4 GB (`docs/developer-toolkit.md:187-218`, `compose.sandbox.yaml:4-12`). |
| Stack BQI QA (`infra/bqi/qa-stack.json`) | Patrones de aislamiento: VPC propia, roles/bucket/namespace QA, presupuesto | Es una propuesta histórica **no aprovisionada** y en NO-GO (`docs/bqi-qa-infrastructure.md:1-9,15-21`). Su diseño **no tiene SSH** (`:34`) y su watchdog de apagado depende de SSM (`:47-52`): es exactamente la dependencia que se quiere retirar. |
| Host PROD 4 GB / QA Lightsail | Nada | PROD es producción; no se usa para el drill. QA/TEST no existen hoy (`scripts/bakata_ops_targets.py:5-9,55-57`; `docs/a3-prod-4gb-consolidation-2026-12-15.md:19-25`). |

**Decisión: instancia dedicada temporal.** Se necesita un host real con agente
SSM instalable/removible, identidad de instancia, consola y SSH independientes,
y presión de memoria 4 GB. El sandbox local se conserva para pruebas de
componentes antes del drill; no sustituye la acreditación.

| Recurso | Diseño |
| --- | --- |
| Cuenta AWS | **Preferido:** cuenta separada `bakata-ssm-exit-sbx`. **Mínimo:** misma cuenta `765761474007` con VPC, roles y denies explícitos. `ssm:DescribeInstanceInformation` no es acotable por recurso (`docs/bakata-control-release-pipeline.md:116`): la cuenta separada es la única barrera fuerte. |
| Tipo EC2 | `t3a.medium` (2 vCPU, 4 GiB) = espejo del host; `t3a.large` (8 GiB) si corren Intelligence, capturas o builds Docker en paralelo. Créditos `standard`. Ubuntu 24.04 LTS amd64 por ID completo, IMDSv2 obligatorio. |
| Swap | 2 GB, `swappiness=10` (el host PROD ya lo tiene). |
| EBS | 80 GB gp3 cifrado, `DeleteOnTermination=true`; snapshot opcional pre-drill. |
| Elastic IP | Una, asociada durante el drill; liberada al destruir. |
| VPC/subred/SG | VPC dedicada `10.98.0.0/16` (sin solape con PROD `172.26.0.0/16`), subred pública `/24`, IGW, SG solo 22 desde el CIDR del operador. Sin peering/TGW/VPN. |
| S3 | Bucket dedicado con versionado, SSE-S3, bloqueo público y prefijos `evidence/`, `authorizations/`, `receipts/`. |
| CloudTrail | Trail propio para poder **probar cero llamadas SSM**. |
| Vida | 72 h (barata) / 120 h (realista), máximo 7 días; tag `TTL` y terminación automática vía EventBridge Scheduler + Lambda (nunca SSM). |

## 2. Recursos y estimación de coste

**Supuestos:** `us-east-1`, on-demand, Linux, mes de 720 h; sin Free Tier; sin
NAT gateway; datos sintéticos. **ESTIMATE, no cotización.**

**Precios unitarios tomados del repo (verificados 2026-12-02):** gp3
`$0.08/GB-mes`; IPv4 pública `$0.005/h` (`docs/bqi-qa-infrastructure.md:175-184`).
Lightsail 4 GB `$24/mes` como referencia de paridad. **La tarifa horaria EC2 de
`t3a.medium`/`t3a.large` no está en el repo: el owner debe verificarla**
(`P_med`, `P_large`). S3 se cita solo como orden de magnitud (~USD 1/mes por
962 MB observado), no como tarifa.

| Ítem | Barata (72 h) | Realista (120 h) | Unitario | Coste |
| --- | --- | --- | --- | --- |
| EC2 on-demand | t3a.medium 72 h | t3a.large 120 h | `P_med`/`P_large` (**verificar**) | `72·P_med` / `120·P_large` |
| EBS gp3 80 GB | 8 GB-mes | 13,33 GB-mes | `$0.08/GB-mes` | `$0.64` / `$1.07` |
| Elastic IP / IPv4 | 72 h | 120 h | `$0.005/h` (**verificar** attached/unattached) | `$0.36` / `$0.60` |
| S3 evidencia | ≤5 GB, 7 días | ≤20 GB, 30 días | **verificar** | bajo |
| Snapshot EBS | 0 | 1 mes | **verificar** | 0 / `80·P_snap` |
| Data transfer | ~0 | ~0 | **verificar** | ~0 |
| CloudTrail + logs | 1 trail | 1 trail | **verificar** | bajo |
| **Subtotal no-cómputo** | | | | **`$1.00` + S3** / **`$1.67` + snapshot + S3** |

**Totales:** `C_cheap = 72·P_med + $1.00 + S3`;
`C_real = 120·P_large + $1.67 + snapshot + S3`. No se dan cifras USD de
cómputo porque `P` no está verificado.

**Referencia de paridad Lightsail:** `medium_3_0` a `$24/mes` ⇒ 72 h ≈ **$2.40**
y 120 h ≈ **$4.00** de cómputo, más S3/snapshot. Es una cifra anclada al repo,
pero corresponde a Lightsail.

**Ahorro:** sin NAT gateway, RDS/ECS/ALB ni endpoints de interfaz; un EIP;
terminación por TTL. Presupuesto de alerta sugerido: USD 10 (las alertas no
son tope duro). **El owner debe verificar todas las tarifas antes de aprobar.**

## 3. Aislamiento respecto a PROD

| # | Frontera | PROD | Sandbox | Control |
| --- | --- | --- | --- | --- |
| 1 | Cuenta AWS | `765761474007` | Cuenta nueva (preferido) o misma | Denies explícitos y SCP si hay Organizations |
| 2 | Región | us-east-1 | us-east-1 | **No es frontera** |
| 3 | Red | Lightsail VPC `172.26.0.0/16` | VPC `10.98.0.0/16` | Sin peering/TGW/VPN; nftables/NACL con deny y contadores |
| 4 | Subred/SG | UFW 22/80/443 | SG solo 22 desde IPv4 del operador | Prueba de conexión fallida + contadores de drop |
| 5 | IAM | Roles PROD | Roles `BakataSsmExitSbx*` | Deny a ARNs PROD; PROD no confía en roles sandbox |
| 6 | SSM | Nodo `mi-00a0a0f9c8820db5c`, documento `Bakata-Prod-Deploy` | **Ningún** parámetro/nodo/documento tras el corte | Deny `ssm:*`; CloudTrail |
| 7 | S3 | Buckets PROD | Bucket dedicado | Deny cruzado |
| 8 | Secrets/KMS | Secretos y CMK PROD | Secreto sintético local/sandbox | Sin `GetSecretValue`/`kms:Decrypt` PROD |
| 9 | DNS/hostname | `bakata.store` | `ssm-exit-sbx.<dominio-sandbox>` | TLS propio |
| 10 | Claves SSH | Huella ED25519 PROD | Par nuevo sandbox | Sin reutilizar clave PROD |
| 11 | OIDC | Environment `production` | Environment `ssm-exit-sandbox` | Sujeto/ref/entorno exactos |
| 12 | Datos | Reales | Solo sintéticos | No restaurar backups PROD |
| 13 | Consola/SSO | Operador SSO existente | Rol/consola limitados al sandbox | Acceso humano separado |
| 14 | Facturación/etiquetas | Tags PROD | `Project=Bakata-SsmExit-Sbx`, `TTL=...` | Presupuesto y watchdog propios |
| 15 | Workstation | Perfil AWS PROD | Perfil AWS sandbox | `AWS_PROFILE` fijo |

## 4. Identidades POSIX y AWS

### POSIX

| Identidad | Tipo | Uso | Permisos |
| --- | --- | --- | --- |
| `svc-bakata-host-agent` | sistema, nologin | Host Agent | Dueño de `/var/lib/bakata-host-agent` y socket; sin sudo ni docker |
| `svc-bakata-sts-broker` | sistema, nologin | STS broker | Socket propio; solo él habla con STS |
| `bakata-ops` | humano | Operación y drill | SSH con clave; sudo allowlist |
| `console-recovery` | local | Consola serie | Sin SSH; password en gestor, rotado tras el drill |
| `www-data` (UID 33) | contenedor WP | Consumidor del socket | Socket `root:www-data 0660`, peer UID 33 |
| `mysql` (contenedor) | contenedor DB | MariaDB | Sin socket en host |

Directorios: `/etc/bakata-host-agent/` `0755 root:root` (config `0640
root:svc-bakata-host-agent`, pública `0444`); `/run/bakata-host-agent/` `0750`;
`/var/lib/bakata-host-agent/` `0750`; autorizaciones `0700`. Unidades con
`NoNewPrivileges`, `ProtectSystem=strict`, `PrivateTmp`,
`RestrictAddressFamilies=AF_UNIX` (agente) y `AF_UNIX AF_INET` (broker).

### AWS

| Rol | Quién lo asume | Permisos (sketch) |
| --- | --- | --- |
| `BakataSsmExitSbxHostRole` (instance profile) | EC2 | `sts:AssumeRole` solo al broker; S3/Secrets sandbox; **Deny** `ssm:*`, `iam:*`, roles/S3/secrets PROD |
| `BakataSsmExitSbxBrokerRole` | Host Agent | `sts:AssumeRole` al workload; `sts:TagSession` solo tags fijos; **Deny** `ssm:*` |
| `BakataSsmExitSbxWorkloadRole` | Broker | S3 prefijo + secreto sandbox; **Deny** `ssm:*` |
| `BakataSsmExitSbxOidcRole` | GitHub OIDC | `s3:PutObject evidence/oidc/`; `sts:GetCallerIdentity`; **Deny** `ssm:*` |

**OIDC:** proveedor GitHub existente, audiencia `sts.amazonaws.com`, sujeto
inmutable `repo:donardi-1997@306037785/bakata@1472601840:environment:ssm-exit-sandbox`,
`ref=refs/heads/main` y `environment=ssm-exit-sandbox`. Si A2 elige un emisor
OIDC propio para el host, la audiencia objetivo sería `bakata-ssm-exit-broker`
(pregunta abierta).

**Sesiones:** `bakata-sbx-broker-<purpose>-<UTC>`,
`bakata-sbx-workload-<purpose>-<UTC>`,
`bakata-sbx-oidc-<run_id>-<run_attempt>`. Duración máxima **900 s**. **Sin
credenciales estáticas:** solo instance profile (o Roles Anywhere/OIDC);
cero IAM users/access keys en la instancia; `/root/.aws/credentials` debe
desaparecer tras retirar SSM.

**Ed25519 del owner:** solo clave fixture. Generada en el sandbox
(`fixture-<sha256(pub)[:16]>`), privada `0400` del operador, pública fijada en
`/etc/bakata-host-agent/owner-fixture.pub`; nunca la real. La autorización es un
JSON canónico firmado con `schema`, `authorization_id`, `key_id`, `scope`
(host, acciones, recursos, `max_session_seconds`), `not_before`/`not_after`
(≤15 min), `nonce`, `request_sha256`, `revocation_ref` y `signature`. El broker
verifica firma, clave fijada, ventana, host, allowlist y nonce no consumido
(CAS), y asume el rol con una session policy que es la intersección. Al
destruir: `shred -u` de la privada y recibo con huella pública + hash de firma.
La firma prueba posesión de la clave fijada, no autoridad real.

**Persistencia durable:** consumo con escritura condicional (`IfNoneMatch:"*"`)
en S3 sandbox o `O_EXCL`+`fsync` local, como el latch de dispatch. Replay y
doble gasto bloqueados.

```
WP (UID33) ── wp.sock ──┐
ops scripts ─ ops.sock ──► Host Agent ──► STS Broker ──► STS 900 s
                                      │
                                      └─ verifica Ed25519 + CAS durable
GitHub Actions ── OIDC ─────────────────────────────► Rol OIDC sandbox
```

## 5. Camino de recuperación independiente

| Camino | Cómo | Quién | ¿SSM? | ¿Host Agent? | ¿Red del guest? |
| --- | --- | --- | --- | --- | --- |
| SSH | `ssh -i <clave-sandbox> bakata-ops@<EIP>`; SG 22 solo IPv4 operador; host key fijada en acta | Operador A3 + owner | **No** | **No** | Sí (sshd/22) |
| Consola del proveedor | EC2 Serial Console / consola web Lightsail | Owner Ardi y A3 | **No** | **No** | **No** (serie/hypervisor) |
| Sesión SSM | `aws ssm start-session` | Roles PROD | Sí | No | Sí (agente) |

**Prueba de independencia:** con `amazon-ssm-agent` enmascarado y
`bakata-host-agent` detenido/renombrado, SSH entra y la consola serie abre.
SSH primero; luego se bloquea el 22 para demostrar que la consola sigue sin red
del guest.

## 6. Procedimiento del drill

**Precondiciones:** actas §8 firmadas; snapshot/recibos; datos sintéticos;
ventana sin captura ni despliegue.

| Fase | Acción | PASS | Evidencia |
| --- | --- | --- | --- |
| 0 | Baseline | Inventario, identidad STS, nodo SSM si aplica, bookmark CloudTrail, hash del paquete, `docker ps`, checksum DB, versiones S3 | `00-baseline.json` firmado |
| 1 | Baseline SSM (espejo PROD) | Un comando SSM exitoso; nodo Online; `/root/.aws/credentials` del agente | Command ID, CloudTrail, metadatos sin secretos |
| 2 | Corte SSM | Agente parado/enmascarado; credenciales borradas; rol sin SSM; `aws ssm` = AccessDenied | `is-active` inactive/masked; bookmark T1 |
| 3 | Operación rutinaria sin SSM | Health, backup S3, secreto sintético, release, ≥20 autorizaciones | `03-routine.json`; STS ≤900 s; CloudTrail T1–T2 con **0** `ssm:*` |
| 4 | Romper Host Agent | stop/mask, binario renombrado, socket eliminado | Cliente falla cerrado; WP sirve; sin sesión STS nueva |
| 5 | Recuperar por SSH | Login, identidad, paquete desde pin, una credencial | Transcripción + ARN de sesión; ≤30 min |
| 6 | Romper y recuperar por consola | 22 bloqueado, consola, login, restaurar agente, desbloquear 22 | Transcripción; ≤30 min |
| 7 | Integridad | WP 200, DB healthy, `CHECKSUM TABLE` igual, backup restaurado en contenedor `--network none`, SHA S3 | `07-integrity.json` sin diffs |
| 8 | Rehabilitar y cerrar | Servicios sin máscara, 3 ciclos OK, CloudTrail sin SSM, recibo firmado | `08-close.json`; recibo S3 versionado |

Cada fase escribe un recibo JSON sanitizado en
`s3://<bucket>/evidence/<drill-id>/` y referencia su acta.

## 7. Criterios de éxito y rollback

| ID | Criterio | PASS | FAIL |
| --- | --- | --- | --- |
| SC-1 | SSM-exit | 0 `ssm:*` en la ventana rutinaria, 0 `GetParameter*`, 0 sesiones, sin agente SSM ni credenciales suyas | Cualquier llamada/parámetro/dependencia |
| SC-2 | Host Agent/OIDC | ≥20 autorizaciones, 100 % ≤900 s, 0 escalaciones, replay rechazado; OIDC falla con entorno/ref incorrectos | Escalación, replay o trust amplio |
| SC-3 | Recuperación | SSH PASS y consola PASS con agente+SSM roto, cada uno ≤30 min | Un solo camino o ninguno |
| SC-4 | Integridad | WP/DB/backup/restore PASS; hashes iguales | Divergencia |
| SC-5 | PROD intacto | 0 llamadas a ARNs PROD; nodo SSM PROD Online y sin comandos nuevos; S3/DNS PROD sin cambios | Cualquier toque a PROD |
| SC-6 | Contención/coste | TTL termina; gasto ≤ techo; EIP liberado | Huérfano o sobrecoste |

**Rollback del drill:** si SSH y consola fallan, terminar la instancia y
restaurar el snapshot (sintético). **No se reactiva SSM como «rollback»**: solo
un acta nueva podría autorizarlo. Si algo tocara PROD (no debe ser posible),
detener todo, preservar evidencia y aplicar
`docs/prod-recovery-two-environments.md` con el owner.

**Rollback final:** destruir instancia, EBS, EIP, roles, VPC y bucket tras
archivar recibos; recurso no borrable ⇒ `Orphan=ssm-exit-sbx`, registro y acta.
PROD no cambia.

## 8. Actas de autorización individuales

**Plantilla:** `ID`, `Estado: NO-GO hasta firma`, `Alcance`, `Recursos exactos
(ARNs/CIDRs)`, `SHA/referencia`, `Ejecutor`, `Aprobador`, `Ventana UTC`,
`Rollback`, `Evidencia`, `Firma`.

| Acta | Acción | Recursos | Rollback | Estado |
| --- | --- | --- | --- | --- |
| SBX-A1 | Cuenta/OU y VPC base | Cuenta nueva o VPC `10.98.0.0/16`, subred, IGW, NACL | Vaciar y borrar VPC | **NO-GO** |
| SBX-A2 | Roles IAM + instance profile + trust OIDC | 4 roles `BakataSsmExitSbx*` | Borrar roles | **NO-GO** |
| SBX-A3 | Instancia EC2 + EBS | `t3a.medium`, 80 GB gp3, AMI fijada, TTL | Terminar; snapshot | **NO-GO** |
| SBX-A4 | Elastic IP | 1 EIP | Liberar | **NO-GO** |
| SBX-A5 | S3 + CloudTrail | Bucket, trail, prefijos | Vaciar versiones y borrar | **NO-GO** |
| SBX-A6 | Consola + SSH | Serial console, par sandbox, SG 22 | Revocar clave; deshabilitar consola | **NO-GO** |
| SBX-A7 | Ejecutar drill | Fases §6 | Terminar; preservar evidencia | **NO-GO** |
| SBX-A8 | Destruir y archivar | Todos | Ninguno (fin) | **NO-GO** |

BAB coordina pero **no autoriza**: la aprobación del owner y los registros de
GitHub/AWS siguen siendo obligatorios.

## 9. Preguntas abiertas

**A1 (ceremonia Ed25519):** (1) custodia de la clave real (hardware, FIDO2,
archivo offline cifrado); (2) formato de firma y canonicalización exactos
(Ed25519 puro, dominio de separación, JSON canónico); (3) derivación de
`key_id` y publicación de la pública; (4) rotación, revocación y recuperación;
(5) quién firma las actas y si hay doble firma; (6) ¿clave pública real en el
sandbox para compatibilidad o solo fixture?; (7) lugar, testigos y registro de
la ceremonia; (8) campos mínimos/prohibidos de la autorización (sin PII).

**A2 (Host Agent / STS broker):** (1) ubicación del paquete; (2) broker local o
central, ¿mTLS?; (3) identidad del host (instance profile, Roles Anywhere u
OIDC); (4) almacén durable y semántica CAS/recuperación; (5) session policy y
tags; (6) OIDC issuer/audiencia host y CI; (7) consumo de secretos desde
WordPress; (8) firma de paquetes, upgrade/rollback y observabilidad; (9)
retirada de SSM (uninstall o mask) y orden de arranque; (10) pérdida de estado
durable o del socket.
