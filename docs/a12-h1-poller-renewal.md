# H-1 — Renovación de la sesión STS del poller (corrección y validación del ~6 %)

Estado: corrección en rama `fix/h1-poller-renewal` (base `cd24a07f`). Ninguna
acción de AWS/SSM/Docker/red; pruebas deterministas con reloj inyectado.
Referencias: `docs/a12-4-readiness-and-t0.md` §5.1 (H-1), `docs/a12-3-closure-act.md`
N9 y V2/V3.

## 1. Defecto

Con el par gestionado del slot expirado, `_ensure` lo rechazaba **en local**
(`credentials-expired`) y no contactaba al broker; solo se pedía renovación
con el par aún válido dentro del margen de 120 s. Como el broker **sí** reemite
cuando el registro expiró (`_dispatch`: `decision_wall >= expires − 120 s` ⇒
nueva emisión), el único punto muerto estaba en el cliente. A eso se sumaba un
retroceso de 15→900 s tras un fallo de renovación (`host_agent_slot.backoff_delay`).

## 2. Corrección

- `host_agent_broker_client.slot_pair_state(config, wall)` clasifica el par con
  el reloj inyectado: `fresh` (> 120 s), `renew` (≤ 120 s, válido) o `expired`.
- Un par **íntegro pero expirado** ya no corta el ciclo: nunca se usa ni se
  borra, y se pide una **sesión nueva** al broker. Un par corrupto, ambiguo o
  con generación/sidecar distintos sigue rechazándose en local sin tocar el
  socket (la relajación solo aplica al código `credentials-expired`, tras
  validar custodia/esquema/generación con la ventana de expiración desactivada
  y confirmar que la expiración está en el pasado).
- Tras la respuesta del broker, si el par anterior estaba expirado, la terna
  devuelta debe tener `expires_at` estrictamente posterior; nunca se acepta el
  par viejo (defensa en profundidad: `_validate_ok_response` ya rechaza todo par
  no vigente al muestrear el reloj antes de devolver).
- Backoff acotado **solo** para fallos de renovación de credenciales:
  `host_agent_slot.credential_backoff_delay` = `min(backoff_delay, 120 s)`
  (`CREDENTIAL_RETRY_CAP`), usado por `slot.run_poll` y por
  `poll_signal.run_poll_signal` (la unidad `poller@.service` ejecuta
  `poll-signal`). La curva genérica `backoff_delay` (hasta 900 s) no cambia y
  sigue gobernando `slot-unavailable`, `blocked`, etc.
- Contratos ajenos intactos: broker, formato del par, margen (120 s), TTL (900 s),
  `host_agent_credentials.py` sin cambios.

Fuera de la delimitación inicial pero necesarios para el punto «acotar el
backoff»: `host_agent_slot.py` y `host_agent_poll_signal.py` (cambio mínimo y
aislado a la rama de fallo de `before_cycle`).

## 3. Pruebas (`scripts/test_bci_host_agent_sts_broker.py`, `PollerRenewalH1Tests`)

Reloj único `TestClock` compartido por broker y cliente (sin `sleep`, sin red):
renovación a los 779/780 s (réplica idempotente vs. sesión nueva); expiración
(901 s y borde exacto de 900 s) con sesión nueva y archivos distintos; latencia
del broker antes y después de publicar (acepta si la terna sigue vigente,
`credentials-expired` si expira durante la espera); fallo de renovación (400/403:
`sts-denied` y recuperación; 429/5xx/timeout: `sts-uncertain`; un único pedido
al broker, una única llamada STS, sin reintento del cliente, par viejo intacto y
nunca servido); respuesta vieja repetida para un par expirado rechazada; par
corrupto + expirado rechazado sin socket; estado `expired` no falsificable;
tope de 120 s del backoff de credenciales con la curva genérica intacta (15, 30,
60, 120, 120…) y línea temporal de recuperación 15+30+60 s. Se adaptó la
aserción previa que exigía «expirado ⇒ sin socket» (ese era el contrato
defectuoso) a «expirado ⇒ un único intento al broker, fallo cerrado, par intacto».

## 4. Hallazgo residual, no corregido (H-2, contrato del broker)

Tras un fallo **transitorio** de STS (429, 5xx, timeout) el broker marca el
registro `uncertain` y responde `operation-uncertain` a toda renovación posterior
hasta una reconciliación explícita (`_check_record_horizon`, BROKER-D9/D11
pendiente Sol MAX). Verificado con las pruebas: el cliente falla cerrado y no
reejecuta, pero el poller **no se recupera por sí solo** de esa clase de fallo.
La corrección de H-1 elimina el punto muerto local y acota el sondeo, pero no
puede levantar ese bloqueo: es decisión de diseño del broker/Sol MAX.

## 5. Validación de la estimación «≈ 3 % por sesión, ≈ 6 % con dos renovaciones»

Cálculo (enumeración exacta con fracciones, 30 000 puntos medios; ventana de
margen W = 120 s; intervalo entre ciclos `G`):
`P(salto) = E[max(0, G − W)] / E[G]` (ventana estacionaria cae entera dentro de un
intervalo).

| Supuesto | P(saltar una ventana) | Dos ventanas | Tres |
|---|---|---|---|
| `G ~ U[105,135]`, ciclo instantáneo | **3,12 %** | **6,15 %** | 9,09 % |
| ídem + ciclo de 2 s | 3,95 % | 7,74 % | 11,4 % |
| ídem + ciclo de 10 s | 8,01 % | 15,4 % | 22,2 % |
| ídem + ciclo de 30 s | 20,0 % | 36,0 % | 48,8 % |

Conclusiones:

1. **La aritmética se sostiene** (3,1 % → 6,2 %), pero es una **cota inferior**:
   supone ciclo instantáneo y cadencia 120 ± 15 s, e ignora la duración del
   ciclo (lectura del broker/S3, hasta 70 s de presupuesto). La cifra «6 %»
   debe leerse como «≥ 6 %, ≈ 8 % con ciclos de 2 s y hasta ≈ 15 % con 10 s»
   para dos renovaciones.
2. **No describe la ejecución observada.** Evidencia (`closure-act` V2/V3 y
   `a12-4` §5.1): emisión 02:14:12,75Z; réplicas 02:14:15,77 / 25,23 / 43,51;
   tres réplicas intermedias sin hora publicada; última 02:27:10Z; siguiente
   ciclo 02:37:03Z. Intervalos: 3,0 s, 9,5 s, 18,3 s, cuatro intervalos que
   suman 746,5 s (media 186,6 s) y 593 s. Todos son coherentes con la curva de
   retroceso (`[step/2, step]`, `step = 15·2^min(n,6)`, tope 900) y **no** con
   120 ± 15 s: del intento 5 en adelante todo intervalo supera 124 s. El ciclo
   siguiente a las 02:27:10Z (4 s antes de abrirse el margen 02:27:14–02:29:14)
   tenía probabilidad ≈ 100 % de caer fuera de la ventana (necesitaba ≤ 124 s;
   el rango era [450, 900] s). Es decir, en esa configuración (sin slot `idle`
   que fije el ciclo normal) el fallo no era un evento del 3 %, sino
   prácticamente seguro; el 3–6 % solo aplica con slot `idle` publicado (P-9).
3. **Limitación:** el `audit.jsonl` completo (SHA-256 `5663ddc8…ff61fb`) no está
   en el repositorio; solo hay 3 de las 7 horas de réplica y la causa sigue sin
   confirmarse experimentalmente. El recálculo valida consistencia, no causalidad.
4. **Efecto de la corrección:** saltar la ventana deja de ser un FAIL. Con el
   par expirado el siguiente ciclo (≤ 135 s + duración) obtiene una sesión
   nueva antes de leer el slot; si el broker no responde, el reintento llega en
   ≤ 120 s (antes hasta 900 s). El riesgo residual de A12-3/A12-4 por esta causa
   pasa de «≥ 6 %» a la clase H-2 (fallo transitorio de STS en la renovación).

## 6. Verificación

`python scripts/test_bci_host_agent_sts_broker.py` y suites relacionadas
(`test_bci_host_agent_pollsignal.py`, `test_bci_host_agent.py`,
`test_bci_host_agent_credentials*.py` si existen) sin omisiones nuevas. Full CI
no ejecutado aquí; sigue siendo obligatorio sobre el SHA exacto antes de integrar.
