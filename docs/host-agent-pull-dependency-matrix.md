# Matriz de dependencias del canal pull (SSM-exit) — preparación de integración local

> Coordinación solicitada por A0 (`a2c9b721-7e42-4f86-9a13-1b2c3d4e5f60`), 2026-12-17.
> Rama/worktree separado `coordination/ha-pull-a2c9b721` sobre `origin/main`
> `efe974ef45acd0c8ab30bf7bdf20f7728a157f4c`. Solo lectura de diseño/código y
> pruebas locales; sin AWS, PROD, TEST remoto, activaciones, despliegues,
> merges ni Full CI. SSM y PROD intactos.
>
> Verificación local en este worktree: `python -m unittest discover -s scripts
> -p 'test_bci_host_agent*.py'` → `Ran 381 tests` · `OK (skipped=35)` (exit 0);
> conteos para el informe: pass=346, skip=35, fail=0.
>
> Este documento NO concede autorización operativa; las aprobaciones del
> propietario y los registros de GitHub siguen siendo obligatorios.

## 1. Qué es el canal pull

El Host Agent lee de Control (S3) qué operación está autorizada, la ejecuta
bajo una sesión STS estrechada por operación y publica claim/recibo; SSM deja
de ser el canal habitual y queda solo para recuperación/emergencias. La
infraestructura de ejecución (host, bucket, roles) es la existente.

## 2. Matriz de dependencias

Estados: **offline OK** = implementado y probado offline; **pendiente** = falta
una pieza, decisión o dictamen; **solo-vivo** = exige sandbox/AWS autorizados.

| # | Capacidad | Componentes (código) | Dependencias | Estado hoy | Bloqueante / siguiente acción |
|---|---|---|---|---|---|
| C1 | Empaquetado reproducible e instalación inerte del Host Agent | `scripts/bakata_hostagent_package.py` + suite | Canal de digest confiable (autenticidad); pin final del propietario | **offline OK** — F2 aprobado en revisión independiente (`54dab5bd`, árbol `b0253d21`, digest `83f14492…`) e integrado sin conflictos sobre `origin/main` (ensayo `978b898f`) | Pin final y publicación del digest por canal confiable; despliegue real solo en sandbox autorizado |
| C2 | Broker STS host-local (emisión estrechada por operación) | `host_agent_sts_broker.py`, `host_agent_broker_client.py`, `host_agent_credentials.py`, `host_agent_sdk.py`, `host_agent_slot.py` | Rol broker + roles destino IAM; anchor/perfil Roles Anywhere; decisiones D-1..D-18 | **pendiente** — F1 `7b71a1b3` (árbol `f2d8ae82`) entregado y verificado por A2; dictamen independiente **detenido por el propietario**; D-12 IAM cerrado; D-1/D-4/D-9/D-11/D-13/D-15/D-17/D-18 pendientes de Sol MAX | Reanudar revisión independiente cuando el propietario lo indique; cerrar decisiones D con Sol MAX |
| C3 | Signer base, PKI y custodia del descriptor | `host_agent_credentials.py`, `host_agent_identity.py` | Binario signer oficial fijado por hash; PKI/anchor/perfiles por rol bajo custodia root | **pendiente** — descriptor exclusivo implementado con ARN sintéticos; helper/PKI reales no aprovisionados (D-4/D-13/D-17) | A3 aporta signer/PKI/nombres reales; aprovisionamiento autorizado |
| C4 | Unidades systemd y disparo por señal | `systemd/*.service|.socket|.path`, `host_agent_poll_signal.py`, `host_agent_signal_gate.py` | Instalación/verificación en sandbox autorizado; permisos systemd reales | **offline OK** para el disparo y el gate; **solo-vivo** la acreditación A-2 (instalar, verificar, habilitar `.path`, proveer) | A-2 en sandbox autorizado; nada activado en ningún host |
| C5 | Lectura del slot y escritura de claim/recibo en S3 | `host_agent_session_policy.py`, `host_agent_state.py`, `host_agent_claim.py`, `host_agent_receipt.py`, `host_agent_stage.py` | Bucket policy + Deny aprobadas; `If-None-Match`/AES256; escritor del slot en Control | **offline OK** con dobles; **solo-vivo** la imposición efectiva (A-5/A-12) | Readback IAM/bucket y negativos en sandbox; A-5 |
| C6 | Autenticación del escritor del slot / propietario | Contrato Ed25519 (`docs/host-agent-ed25519-contract.md`) | Registro de claves criptográficamente íntegro (D-03); ancla 24 h; pines `owner-authorization` y `verifier-attestation`; verificador humano A3 | **pendiente** — contrato v3.6 ratificado (`634CBB72…`); el doc local no lo refleja; sin claves reales | A1 aporta texto vigente; A3 verifica; PR documental de A2 |
| C7 | Medición de invocaciones SSM y baseline | `host_agent_ssm_meter.py` | CloudTrail/CloudWatch de la cuenta; ventana de medición | **solo-vivo** — baseline medida: 8006 `SendCommand`/30 d, USD 16,214/30 d (7907 USE1-HybridInvocation) | Ventana viva de 7/30 días tras A-2/A-5/A-12 y comparación ≥95 % |
| C8 | Recuperación/emergencia con SSM | Procedimiento de rescate independiente (`docs/host-agent-signer-accreditation.md` §2, borradores de A2) | Ensayo de rescate independiente; titular/suplente/SSH/RTO; ventana y firmas | **pendiente** — diseño NO-GO hasta acreditar; 8 decisiones del propietario sin respuesta | Decisiones del propietario; ensayo de rescate antes de enmascarar SSM |
| C9 | Despliegue del paquete desde Control (S3) | `infra/ops-control/storage-template.json` | Cuenta/bucket/roles/escritor del sandbox | **pendiente** — sin sandbox designado | A3/propietario: cuenta, bucket, roles, anchor, nodo y escritor |

## 3. Dependencias externas por agente (mensajes BAB enviados)

| Agente | Qué se le pide | Impacto si no responde |
|---|---|---|
| A1 | Texto contractual Ed25519 vigente (v3.5/v3.6, D-01..D-05), origen/fijación de los ARN resueltos del descriptor del broker (D-4/D-17), custodia del registro (D-03) | C6 y C3 quedan en espera; no se puede provisionar custodia |
| A3 | Sandbox de acreditación (cuenta/bucket/roles/anchor/nodo/escritor), signer oficial + PKI/perfiles, readback IAM/Deny, verificación Ed25519, ventana viva y ensayo de rescate | C3, C4, C5, C7, C8, C9 quedan en espera |
| A5 | Bloqueantes de su ámbito (identidades de servicio del host, operación WA, cupos) y si depende del canal pull o participa en la ventana de acreditación | Sin impacto hasta confirmar su ámbito |

## 4. Bloqueantes vivos (resumen)

1. **Dictamen independiente de F1** detenido por el propietario (C2).
2. **Decisiones D pendientes de Sol MAX** (C2/C3): D-1, D-4, D-9/D-11, D-13, D-15, D-17, D-18 y precisiones D-7/D-8.
3. **A3**: sandbox, signer/PKI reales, readback IAM (C3-C9).
4. **A1**: contrato Ed25519 vigente y custodia del registro (C6).
5. **Propietario**: 8 decisiones operativas de la ventana viva y autorización para enmascarar SSM (C7/C8).

## 5. Qué queda fuera de este documento

- No acredita autorización efectiva, ni intersección de políticas, ni capabilities de systemd instaladas.
- No sustituye el dictamen independiente ni el Full CI del SHA consolidado antes de integrar.
- No retira ni enmascara SSM: eso exige A-2/A-5/A-12 acreditadas y autorización explícita.
