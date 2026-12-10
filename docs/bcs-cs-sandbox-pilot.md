# BCS — Sandbox de Customer Service y manual operativo del piloto

Estado: preparado para el piloto **determinista** (sin Bedrock). Todas las
banderas comerciales permanecen en `false` hasta autorización del operador.
Referencias: `docs/bcs-meta-sandbox.md` (Meta), `docs/bcs-operations-runbook.md`
(incidentes), `docs/bcs-go-no-go.md` (gates).

## 1. Sandbox aislado

Se reutiliza el Developer Toolkit (instancia propia por worktree; nunca se
detienen proyectos de otros agentes):

```powershell
. .\scripts\dev_env.ps1
python scripts\dev_sandbox.py init control
python scripts\dev_sandbox.py up control
python scripts\dev_sandbox.py bootstrap control
```

El hash de instancia aparece en `dev_sandbox.py list` o en
`.sandbox/control/.env` (`COMPOSE_PROJECT_NAME=bakata-sbx-<hash>-control`). El
puerto también está en ese archivo y es solo loopback.

### Configuración determinista (sin IA externa)

```powershell
$project = "bakata-sbx-<hash>-control"
docker compose -p $project exec -T wordpress php -r 'require "/var/www/html/wp-load.php"; update_option("bakata_bcc_settings", ["ai_provider"=>"rules","ai_external"=>false,"auto_reply"=>false,"live_send"=>false,"campaigns"=>false,"order_writes"=>false,"media_ai"=>false]); echo "settings-ok\n";'
```

### Verificación de solo lectura

```powershell
docker compose -p $project exec -T wordpress php /var/www/html/wp-content/plugins/bakata-core/bin/meta-readiness.php
docker compose -p $project exec -T wordpress php /var/www/html/wp-content/plugins/bakata-core/bin/bcs-control-projection.php
docker compose -p $project exec -T wordpress php /var/www/html/wp-content/plugins/bakata-core/bin/action-scheduler-observability.php < /dev/null
```

Esperado: `meta-readiness` sale 3 con nombres/booleanos (faltan secretos Meta);
`bcs-control-projection` sale 0 o 3; `action-scheduler-observability` sale 0 sin
ejecutar la cola. Ninguno imprime secretos.

### Cierre

```powershell
python scripts\dev_sandbox.py down control --volumes
```

## 2. Onboarding Meta del operador (sin compartir secretos)

Guía exacta: `docs/bcs-meta-sandbox.md` (§5b y §2b). Reglas del piloto:

1. El operador crea la app de Meta y usa el **número de prueba**.
2. Los secretos se escriben directamente en `wp-config.php`/entorno desde una
   sesión autorizada del host. **Nunca** por chat, GitHub, BAB ni capturas.
3. `Phone number ID` y `WABA ID` se guardan en la bandeja (solo dígitos).
4. El webhook HTTPS se verifica con el challenge; `messages` se suscribe en Meta.
5. Se comprueba con `meta-readiness.php` (booleanos), nunca con los valores.
6. Si un secreto se filtró: revocarlo en Meta y rotarlo.

## 3. Validación del piloto (determinista)

Con credenciales del operador y autorización:

| Área | Caso | Evidencia |
|---|---|---|
| Mensajes | Entrante, duplicado, fuera de orden | Inbox deduplicado; estado no retrocede |
| FAQ | Pregunta configurada | Borrador con texto configurado |
| Identidad | Pedido sin identidad / con 2 factores | Sin datos / estado+guía+total |
| Pedidos | Pedido ajeno, inexistente | Negativa indistinguible y rate limit |
| Outbox | Envío simulado, reintento, ambiguo | Un solo envío; ambiguo no se reintenta |
| Humano | Reclamo → handoff, pausa, reanudación | Sin borradores de IA en humano/pausa |
| CSAT | Encuesta pendiente + nota | Agregado sin cuerpo del mensaje |
| Privacidad | Borrado/explotación | Sin PII; auditoría por códigos |

Automatizable offline: `scripts/test-bcc-journey.php` y las suites
`test-bcc-*`. En sandbox real se repite con el número de prueba y se conservan
evidencias sanitizadas.

## 4. Manual operativo breve

- **Bandeja:** modos `ai`, `human`, `paused`. «Tomar chat» pasa a humano y asigna.
- **Nunca** se prometen precios, stock, descuentos, fechas de entrega, reembolsos
  ni compensaciones sin dato verificado.
- **Identidad:** pedir correo de la compra + apellido/código postal; el número de
  pedido solo no prueba identidad.
- **Posventa:** garantías/devoluciones se clasifican y se escalan; un asesor
  decide. CS no cancela ni reembolsa.
- **Pagos (#516):** se informa el estado verificado de Woo/MP; un pendiente no es
  «pagado»; la URL de retorno no es prueba.
- **Etiquetas:** `vip`, `mayorista`, `reclamo`, `seguimiento` (máx. 10 por
  contacto, 40 caracteres).
- **Plantillas:** inventario en la bandeja + allowlist opcional; nunca se envían
  desde esa pantalla.
- **Horarios/tono:** configurables; por defecto horario Colombia y tono neutral.
- **Kill switch:** detiene envío, campañas, IA y agentes. Ver runbook.
- **Escalar:** reclamo sensible, pago dudoso, pedido ajeno, intención fuera de
  catálogo o cliente que pide persona.

## 5. Dependencias y condiciones de reactivación

| Dependencia | Dueño | Reactiva cuando |
|---|---|---|
| Credenciales sandbox Meta (WABA, número, token, app secret, verify token, phone ID, HTTPS) | Operador | Se configuran sin exponerse y se autoriza el piloto |
| #517 (exactitud CI) | A5/A2 | #520 integrado; Full CI verde |
| Contrato de estados comerciales #516 | A6/A3 | A6 confirma mapeo y flujos |
| Observabilidad del piloto | A1 | Control muestra webhooks/outbox/frescura |
| Pruebas E2E del piloto | A4 | Define y ejecuta la suite con credenciales |
| Despliegue autorizado | A3 + Operador | Candidato BPR aceptado y ventana aprobada |

Sin esas condiciones no se envían mensajes reales, no se activan proveedores y
no se generan gastos.
