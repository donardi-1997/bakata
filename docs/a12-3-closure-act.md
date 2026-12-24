# Acta de cierre A12-3 — emisión STS del broker (retry 2026-12-19)

**Estado: BORRADOR SIN FIRMAR.** Recoge solo lo que los registros existentes
permiten afirmar. No es una acreditación: la acreditación exige la firma de una
persona distinta de quien ejecutó (`docs/broker-unit-and-a12-window.md`, «Regla de oro» y §2.6).
Esta acta no repite pruebas, no fabrica evidencia y no modifica ningún criterio.

Fuentes leídas (todas en solo lectura): expediente del repositorio
(`docs/broker-unit-and-a12-window.md`, `docs/host-agent-signer-accreditation.md`),
`%TEMP%\opencode\l4-evidence\` (`run5/preconditions/`, `run5-evidence-manifest.sha256`)
y, por SSH solo lectura, `/root/a12-3-retry-evidence-20261219/`,
`/root/a12-3-evidence-20261218/`, `/root/a12-3-retry-backup-20261219/`,
`/var/lib/bakata/host-agent-broker/` y `/etc/bakata/host-agent-broker/` del
sandbox `ip-172-26-6-183` (lectura 2026-12-19T11:20–11:25Z). Sin llamadas AWS,
sin escritura en el sandbox.

## 1. Identificación

| Campo | Valor | Estado |
|---|---|---|
| Fecha del acta | 2026-12-19 | — |
| Intento original | 2026-12-18T23:45:44Z–23:45:57Z | **FALLÓ**: `AccessDenied` (HTTP 403, `sts_request_id` `ce96ff6e-…`) hacia `role/BakataHostAgentPollerSbxC8`; el poller salió con `session-policy-unavailable` |
| Retry (objeto de esta acta) | arranque `…sts-broker.socket` 02:14:09Z; emisión 02:14:12,75Z; expira 02:29:14Z | verificado (§3) |
| Ventana UTC | **2026-12-19T02:14:09Z → 02:29:14Z** (≈15 min = vida de la sesión). Copia de evidencia sellada 02:15:10Z | verificado |
| Host | `ip-172-26-6-183`, `host=bakata-sbx-c8-sandbox` (etiqueta de sesión) | verificado |
| Paquete instalado | `/opt/bakata-host-agent`, instalado 2026-12-19 02:11:59Z; `source_commit` **`094e1ac2e9e3df97ff5218500fbe063435289a2c`**, `source_tree` `f22b4c778727c7defbd3f7c0cc729094be6f75ce`, manifiesto SHA-256 `934a2e6f…cc61` (`934a2e6fbe6522b132fab1ac7322e084527802f3616b2e18a2b5e4418bf0cc61`) | verificado |
| Ficheros del paquete implicados | `host_agent_sts_broker.py` `674f3380…d27e`; `host_agent_broker_client.py` `5d778f73…4c51` — coinciden con el manifiesto y con el disco | verificado |
| SHA del colector/rama de trabajo | `3ad63a1c` (lo usa el colector A-12 de L4; **no** es el paquete del broker) | informativo |
| Sesión STS | `DurationSeconds=900`, `issuance=2`, `session_name=bakata-ha-p-s-1b5767f0d89e7f598cc9f1d555f22f7b-2`, `sts_request_id` `dbda02f3-ddbd-4f87-a50d-8272e6cec96f`, `policy_bytes=279`, `policy_sha256` `e2108e26…f19f` | verificado |
| Rol de emisión (sesión base Roles Anywhere) | `arn:aws:iam::765761474007:role/bakata-sbx-c8-broker` | verificado **por configuración** (ver §4-N2) |
| Rol de destino de la sesión | `arn:aws:iam::765761474007:role/bakata-sbx-c8-poller` (servicio `poller`, `peer_uid=999`, `kind=slot.read`) | verificado |
| ARN de PROD | Ausente: 0 coincidencias de `prod`, `BakataHostAgent…` (sin `Sbx`) y `BakataProd…` en los 3 ficheros; único ARN de rol = `bakata-sbx-c8-poller`; única cuenta `765761474007` | verificado (alcance: ver §4-N4) |
| SSM en audit/journal | **0** coincidencias de `ssm`, `sso`, `imds`/`169.254` en los 3 ficheros; 0 de `ssm` en `journalctl -u 'bakata-host-agent-*' --since 2026-12-19 02:00` hasta 11:12Z | verificado |

## 2. Alcance: qué cierra esta acta y qué no

El directorio `a12-3-retry-evidence-20261219` demuestra **la emisión por el broker
de una sesión STS de 900 s con `Policy` de sesión exacta al rol `poller`**, con
reintentos idempotentes y sin SSM en sus registros. **No** cubre el criterio
**A12-3 del §2.6** («Espera cumplida»: `.path` y poller antes del `sleep`, ≥2
ciclos en la espera, publicación tras `T_FLOW`, `T_FLOW − T_MASK > 900 s`):
no existen `T_MASK`, `T_FLOW`, `.path` armada ni publicación de slot en estos
registros. Firmar esta acta **no** acredita A12-3 §2.6, ni A12-1…A12-8, ni el
cierre de C8.

## 3. Hechos verificados (con evidencia)

| # | Hecho | Evidencia (SHA-256) |
|---|---|---|
| V1 | Orden de arranque `socket` 02:14:09 → `service` 02:14:10 → `poller@sandbox` 02:14:12 (`systemctl show ActiveEnterTimestamp` y journal coinciden) | `journal.txt` `d1f80924…77a6` (`d1f809247c57d93e5b6719df4d7a1eee645a8e2b3cc9427af8ff0c18fe5a77a6`) |
| V2 | **Una** emisión real (`status=ok`, sin `idempotent_replay`) 02:14:12,75Z; `expires_at` 02:29:14Z (= +900 s); `sts_error_code=null` | `journal.txt`; `audit.jsonl` del broker (9 filas: 1 denegada 12-18, 1 real, 7 réplicas idempotentes; hasta 02:27:10Z; SHA-256 a la lectura `5663ddc8d2617fc29a2f941790fc1d25a3bfb8d3a8c054da3fc6f61cc7ff61fb`) |
| V3 | Réplicas idempotentes (`idempotent_replay=true`, misma `generation` e `issuance=2`) en 02:14:15,77, 02:14:25,23 y 02:14:43,51 sin nuevo `AssumeRole` | `audit-tail.jsonl` `5528cf95…926f` (`5528cf95a71286134999cb0ed4bcba3316735555f8634919a50c4199fa1e926f`) |
| V4 | Ciclos del poller 02:14–02:40Z: 7 × `blocked/slot-unavailable` y 1 × `credentials-unavailable` (posterior a la expiración); **ninguno** `signaled`; no se publicó slot | `journal.txt`; `journalctl -u bakata-host-agent-poller@sandbox` |
| V5 | Estado de replay del servicio `poller`: `state=issued`, `role_arn` poller, `issuance=2`, `first_attempt_at` 2026-12-18T23:45:55Z (el intento fallido) | `replay.after.json` `b4306c30…df127` (`b4306c30c00f5064c49d30f94c6130fdd71ffcf1788a083b4e75922dbb9df127`; contiene un `access_key_id` temporal: no copiar a Git) |
| V6 | Causa del primer fallo: nombre de rol de destino equivocado (`BakataHostAgentPollerSbxC8`) → `AccessDenied`; el retry usa `bakata-sbx-c8-poller` | `/root/a12-3-evidence-20261218/{audit.jsonl 04ddc051…1c1e, journal.txt 7841458e…c567, replay.json 212ebbf7…2727}` |
| V7 | La configuración base no cambió entre ambos intentos: `base-signer.json` mtime 2026-12-18T23:45:03Z (anterior a 02:14), `emitter_role_arn=…:role/bakata-sbx-c8-broker`, `ttl_seconds=900`, anchor `ae246e60-…`, profile `b658f02e-…`; `broker.json` mtime 22:33Z, SHA-256 `4208a3a0…40fe` | lectura SSH 11:2xZ; `run5/preconditions/P1-P10-host-readonly.txt` §P1.3 (SHA-256 `912328c3…4a16`, capturado 2026-12-19T10:00:05Z) |
| V8 | TTL 900 s por unidad y código (`DURATION_SECONDS = 900`, `TTL_SECONDS = 900`) | `P1-P10-host-readonly.txt` §P1.2 |
| V9 | Copias previas al retry con hashes (`proposal-broker.json`, `proposal-identity.json`, `replay.json.before`, `sandbox-target.json`) | `/root/a12-3-retry-backup-20261219/SHA256SUMS` (prefijo SHA-256 `8d634a4425966989…`; hash completo no capturado) |

## 4. No verificado / no consta (no se declara PASS)

| # | Punto | Por qué no consta |
|---|---|---|
| N1 | Criterio A12-3 §2.6 y toda la ventana A-12 | Sin marcas `T_MASK/T_FLOW/T_CLOSE`, sin `.path` armada (`signal@sandbox.path` figura `inactive` a 11:22Z y `journal.txt`, que solo filtra socket/broker/poller, no puede probar su armado), sin publicación |
| N2 | Emisor real de la sesión | `audit/journal` registran solo el rol **destino**. El emisor se infiere de `base-signer.json` (inmutado desde 23:45:03Z). Falta el evento CloudTrail `AssumeRole` de `dbda02f3-…` (identidad `…assumed-role/bakata-sbx-c8-broker/…`); no se consultó AWS |
| N3 | Estado de SSM durante 02:14–02:29Z | Los 3 ficheros no registran SSM ni como activo ni como parado. A las 10:00Z estaba `active/enabled` (P1.4). «Cero SSM» significa **ausencia en los registros del broker**, no «SSM parado» ni «cero eventos CloudTrail». No hay cobertura de trail en esa ventana en los registros revisados (el primer digest de trail del retry L4 es 02:35:09Z) |
| N4 | «Sin ARN de PROD» | Es ausencia por texto en 3 ficheros y en la configuración leída; no prueba que el rol `bakata-sbx-c8-broker` carezca de permisos hacia PROD (la cuenta `765761474007` es compartida con PROD). Eso requiere readback IAM firmado |
| N5 | Imposición efectiva de la `Policy` de sesión por STS | La política solo se ve por hash/tamaño; no hay prueba negativa viva (acción fuera de política) |
| N6 | Negativos de peer (`SO_PEERCRED`) y arnés revisado | No ejecutados en estos registros |
| N7 | Acto firmado con SHA/ventana autorizados (P-1 del §1.2) y revisión independiente (P-10 del §1.2) | No se localizó en los ficheros examinados; el bundle del sandbox no incluye acta |
| N8 | Descripción de las unidades | Las unidades se describen `(PROPOSAL, not installed)` y están `enabled=disabled`; hashes de unidad no cotejados en esta acta |

## 5. Estado de unidades (lectura 2026-12-19T11:21–11:22Z)

| Unidad | `is-active` | `is-enabled` | Activa desde |
|---|---|---|---|
| `bakata-host-agent-sts-broker.socket` | active | disabled | 02:14:09Z |
| `bakata-host-agent-sts-broker.service` | active | disabled | 02:14:10Z |
| `bakata-host-agent-poller@sandbox.service` | active | disabled | 02:14:12Z |
| `bakata-host-agent-signal@sandbox.path` | inactive | disabled | — |
| `bakata-host-agent-executor@sandbox.service` | inactive | disabled | — |
| `bakata-host-agent-stage@sandbox.service` | inactive | disabled | — |
| `bakata-host-agent-install@sandbox.service` | inactive | static | — |
| `amazon-ssm-agent` (deb) | **active** | enabled | 11:00:21Z (reinicio de L4-e; fuera de cualquier ventana A-12) |

Broker, socket y poller siguen activos desde 02:14Z; el poller devuelve ahora
`credentials-unavailable` (la sesión de 900 s expiró). Estado local
`/var/lib/bakata/host-agent*` conservado (no se borra).

## 6. Aclaración L4-e / ACT-L4-RETAIN

- **L4-e** (retirada/limpieza del instrumento de auditoría) tiene **PASS de
  acreditación previa**; esta acta no lo reevalúa.
- **La limpieza efectiva está pendiente por `ACT-L4-RETAIN`** (identificador
  recibido en el encargo; no consta definido en `docs/` del checkout): el
  instrumento **sigue vivo en el sandbox**. Evidencia: `run5/L4e-host-state-retained.txt`
  (2026-12-19T11:13:40Z: `amazon-ssm-agent` deb activo/enabled, `/root/.aws`
  con credenciales presentes, broker y poller activos), lectura SSH 11:20Z
  (SSM activo desde 11:00:21Z, `/root/.aws` mtime 10:46Z) y
  `run5/L4e-trail-status.json` (trail `bakata-sbx-c8-ssm-trail`
  `IsLogging=true`; no re-consultado por AWS aquí). Rol `bakata-sbx-c8-ssm` y
  nodo `mi-07ab148bcec2eab4d` figuran en `run5/scope.json`.
- El texto sin comitear de `docs/l4-test-ssm-dossier.md` §8.1 («L4-e retiró por
  completo el instrumento») describe el fin de **run4**; **no** describe el
  estado actual tras run5.
- El instrumento retenido no cuenta como evidencia de A12 ni autoriza su
  reutilización; liberarlo requiere el acto de limpieza (fuera de esta acta).

## 7. Corrección de lectura previa

`run5/preconditions/P1-P10-host-readonly.txt` §P10.3 muestra
`sha256sum: '/etc/bakata-sbx/registry/anchor.json'$'\r': No such file`. Es un
**artefacto de CRLF** del comando de captura, no ausencia: `anchor.json` existe
(root 0400, 510 B, SHA-256 `b9769687…2353`; relectura 11:22Z). No se debe citar
ese renglón como «ancla ausente».

## 8. Dictamen propuesto (a decidir por el firmante)

> Tramo «emisión STS 900 s del broker (`bakata-sbx-c8-broker` →
> `bakata-sbx-c8-poller`) en sandbox, retry 2026-12-19»: **respaldado** por V1–V9,
> con N2–N6 abiertos. Criterio A12-3 §2.6: **no respaldado** por estos
> registros (N1). Estado A-12/C8: **no acreditado**.

Para cerrar N2/N3/N5 sin repetir la prueba de emisión bastan lecturas: evento
CloudTrail `AssumeRole` de `dbda02f3-…`, y readback IAM/`simulate-principal-policy`
(solo lectura) del rol `bakata-sbx-c8-broker` hacia recursos PROD. No se piden aquí.

## 9. Firmas (rellenar a mano; ejecutor ≠ firmante)

| Campo | Valor |
|---|---|
| Redactó el acta (lectura de registros) | Claude Sonnet 5.5 (agente) — sin firma de acreditación |
| Ejecutor de la prueba original (persona) | ⟨nombre⟩ |
| Propietario/firmante (persona distinta del ejecutor) | ⟨nombre⟩ |
| Dictamen elegido | ☐ respaldado con N abiertos  ☐ no respaldado  ☐ otro: ⟨…⟩ |
| N abiertos aceptados explícitamente | ⟨N2 ☐ N3 ☐ N4 ☐ N5 ☐ N6 ☐ N7 ☐⟩ |
| Fecha y hora UTC de la firma | ⟨YYYY-MM-DDThh:mm:ssZ⟩ |
| Firma / huella de la firma | ⟨…⟩ |

## 10. Adenda 2026-12-19T11:45Z (conciliación; el texto anterior no se modifica)

Lectura de solo lectura al sandbox `ip-172-26-6-183` (11:38Z) y a AWS. Detalle y
fuentes en `docs/a12-4-readiness-and-t0.md`.

| Punto | Adenda |
|---|---|
| N8 (hashes de unidades) | **Cotejados:** las 7 unidades instaladas (2026-12-18T22:33:11Z) tienen SHA-256 idéntico al del árbol `/opt/bakata-host-agent/infra/host-agent/systemd/` (7 de 7). El texto «PROPOSAL, not installed» de `sts-broker.socket`, `sts-broker.service` y `stage@.service` es un literal del fichero de unidad, no un estado. Contenido del drop-in `10-sandbox-target.conf` (98 B) no leído |
| §5 (estado de unidades) | **Sin cambios** a las 11:38Z: socket, broker y `poller@sandbox` `active` desde 02:14:09/10/12Z; `.path`, ejecutor, stage e install `inactive`; ninguna `enabled`; `amazon-ssm-agent` `active` desde 11:00:21Z. Sin unidades ni procesos de verifier/observer |
| N1, N2, N4, N5, N6, N7 | **Reasignados por etapa**, sin cambiar criterios: N1 → ventana A12-4; N2 y N4 → lecturas previas; N5 y N6 → puertas previas (AE-S); N7 → firma (`docs/a12-final-signature-dossier.md`). Ver `a12-4-readiness-and-t0.md` §2 |
| **N9 (nuevo)** | La renovación de sesión del poller **no está garantizada tras 900 s**: tras la última réplica (02:27:10Z, 4 s antes del margen de 120 s) el ciclo de 02:37:03Z devolvió `credentials-unavailable` sin tráfico del broker. Es coherente con `host_agent_broker_client.py:445-460` (par expirado rechazado localmente) y con el retroceso de 15–900 s de `host_agent_slot.py:33-36` ante `slot-unavailable`. Causa **no confirmada experimentalmente**. Afecta a A12-4 (`a12-4-readiness-and-t0.md` §5.1) y **no** modifica el dictamen propuesto del §8 (la emisión de 900 s sí se verificó). **Nota — superado por H-1 (en rama, no integrado):** el rechazo local del par expirado y el retroceso de 900 s tras un fallo de renovación se corrigen en `fix/h1-poller-renewal` (`docs/a12-h1-poller-renewal.md`); la corrección no integra hasta Full CI del SHA exacto y no modifica este acta. Queda abierto H-2 (registro `uncertain` sin autorrecuperación, BROKER-D9/D11) |