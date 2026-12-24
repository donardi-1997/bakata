# Verifier y Observer one-shot — diseño mínimo

Estado: **implementación offline, sin activar**. No hay claves reales, ni
servicio systemd, ni AWS/SSM/red en este incremento. Cumple el contrato de
`docs/host-agent-ed25519-contract.md` (§2, §2.1, §3, §5) sin modificar
`host_agent_ed25519.py`: el formato del acta, el registro y `verify_act` son los
existentes; estos programas solo **producen** actas verificables por ellos.

Archivos:

- `infra/host-agent/host_agent_verifier.py`: firmante `verifier-attestation` y
  núcleo compartido (custodia, carga de clave, estado anti-replay, salida
  cerrada, CLI).
- `infra/host-agent/host_agent_observer.py`: firmante `observer-attestation`;
  solo añade las reglas propias del observador.
- `scripts/test_bci_host_agent_verifier_observer.py`: 29 pruebas deterministas.

## 1. Forma de ejecución

Programas **one-shot**: arrancan, leen entradas de fichero, escriben **una**
línea JSON por stdout y terminan. Sin daemon, sin puerto de entrada, sin red,
sin `subprocess`. Código de salida `0` (firmado) o `2` (rechazado).

- Un **usuario de SO por servicio** (p. ej. `bakata-verifier`,
  `bakata-observer`), nunca root (`custody-root-forbidden`).
- Una **clave Ed25519 por servicio**, leída **solo** de su propia custodia.
  Nunca la del propietario, el verificador/observador contrario, `host-identity`
  ni la del ejecutor.
- La clave pública está **fijada por SHA-256** (`--pin-sha256`, huella de los 32
  bytes de la clave pública, la misma de `registry_matches_pins`).

```text
python host_agent_verifier.py \
  --custody /srv/custody/verifier --registry REGISTRY.json --pin-sha256 <hex64> \
  --verifier-identity <token> --roster ROSTER.json \
  --receipt RECEIPT.json --evidence EVIDENCE.json --request REQUEST.json
# observer: igual con --observer-identity
```

Las entradas (`registry`, `roster`, `receipt`, `evidence`, `request`) son JSON
canónico, cerrado, ≤ 16 KiB, ficheros regulares sin symlink. El reloj es el del
SO; **no existe** `--now`. Una fecha de la petición nunca sustituye al reloj.

## 2. Custodia

Directorio propio del servicio, único lugar desde el que se lee la clave y el
único lugar donde se escribe:

| Fichero | Contenido | Modo |
|---|---|---|
| `custody.json` | `{schema, service}`; el servicio debe coincidir | 0600/0400 |
| `signing.key` | semilla Ed25519 de 32 bytes en base64url | 0600/0400 |
| `state.json` | `{schema, service, key_sha256, sequence, seen[]}` | 0600 |
| `state.lock` | cerrojo `O_EXCL` durante la ejecución | 0600 |

`Custody.open()` valida **antes de leer ningún fichero**: no root; el directorio
existe, es un directorio sin indirección de symlink (`realpath` idéntico),
pertenece al `euid` del proceso y tiene modo exactamente `0700`; y el marcador
nombra a este servicio. Cada fichero: regular, mismo propietario, `nlink==1`,
modo 0400/0600, sin symlink (`O_NOFOLLOW`). Consecuencias:

- Un servicio apuntado a la custodia del otro falla con `custody-not-owned`
  **sin leer un solo byte** de ella (probado: cero lecturas bajo esa ruta). El
  SO (0700, otro uid) lo refuerza; el programa no depende solo del SO.
- La custodia de otro servicio del mismo uid falla con
  `custody-service-mismatch`.
- Una clave ajena colocada en la custodia falla por huella
  (`pinned-key-mismatch`) o por propósito (`key-purpose-mismatch`).
- Las únicas escrituras posibles son `state.json` (vía `state.json.tmp` + rename
  atómico + fsync) y `state.lock`; `PosixFs` rechaza cualquier otro nombre.
  `PosixFs` se niega a ejecutarse fuera de POSIX (`custody-unsupported-platform`).

## 3. Carga de clave y registro

1. Se lee la semilla propia, se deriva la pública y se compara su SHA-256 con el
   pin (`pinned-key-mismatch`).
2. Se carga el registro (`ed.Registry.from_document`, `registry-invalid`) y se
   busca la clave por su pública: debe existir (`key-not-registered`), estar
   registrada **exactamente para el propósito del servicio**
   (`key-purpose-mismatch`: la clave del observador en el verificador, la del
   propietario o la de host, todas fallan) y ser vigente y **no revocada** en
   `now` (`key-revoked-at-signed-at`, `key-not-valid-at-signed-at`).
3. El registro duplicado de una clave pública entre propósitos ya lo rechaza el
   registro (`reused-public-key`); el observador además invoca
   `ed.check_observer_independence`.

El registro no se autentica aquí: su autenticidad (ancla firmada, sucesión) es
trabajo del consumidor (`verify_anchor_chain`). Aquí aporta `key_id`, vigencia,
revocación e independencia. Riesgo residual explícito: un registro viejo sin una
revocación reciente haría firmar con una clave ya revocada; la mitigación es
proveer siempre el registro vigente y fijar `updated_at` (se rechaza si es del
futuro).

## 4. Verifier

Entradas: recibo `release.install` (`host_agent_receipt.validate`, canónico),
evidencia (`bakata-host-agent-closeout-evidence-v1`), petición con los
resultados que el solicitante **afirma** y el roster de identidades
(`bakata-host-agent-identity-roster-v1`: propietario, verificador, host).

Recalcula seis hechos independientes del recibo y la evidencia, cada uno PASS
o FAIL: `receipt-succeeded`, `operation-bound`, `receipt-bound`,
`release-bound`, `correlation-bound`, `interval-bound` (el intervalo declarado
es exactamente `started_at..completed_at` del recibo). Antes comprueba los
hashes: `receipt-sha256-mismatch`, `evidence-sha256-mismatch`.

- Firma **solo si** `resultados afirmados == recalculados`. Si difieren:
  `results-mismatch` con `detail` = nombres discrepantes. Un resultado
  honestamente FAIL (p. ej. recibo `failed`) sí se firma, porque la atestación
  es de que ese es el resultado verdadero; afirmar PASS sobre ello se rechaza.
- Independencia: la identidad del verificador no puede ser la del propietario
  ni la del host/ejecutor (`verifier-not-independent`) y debe coincidir con la
  del roster (`roster-identity-mismatch`).
- `now >= completed_at` (`clock-before-receipt`).
- Payload firmado = exactamente `PAYLOAD_FIELDS["verifier-attestation"]`.

## 5. Observer

Firma `correlation_id`, `operation_id`, `receipt_sha256`, `evidence_sha256`,
`observed_at`, `observer_identity`, `execution_authorized=false`. Exige un recibo
`release.install` **succeeded**, y comprueba: hashes de recibo y evidencia,
`operation_id`/`correlation_id` contra la acreditación, y que la evidencia
esté ligada al recibo, release y correlación (`evidence-not-bound`).

Reglas de tiempo (reloj propio, nunca el de la petición):

- `observed_at < installed_at` de la acreditación del recibo →
  `observed-before-install` (el suelo viene del recibo, no del solicitante).
- `observed_at < collected_at` de la evidencia → `observed-before-evidence`.
- `observed_at > now + 5s` → `observed-in-future`.

Independencia: `observer_identity` distinta de propietario, verificador,
`host_identity` del roster y `host_id` del recibo (`observer-not-independent`);
clave distinta de todo otro propósito (§3).

## 6. Anti-replay y estado

`state.json` guarda `sequence` por clave y el conjunto `seen` de hechos ya
atestados (clave de replay = SHA-256 de propósito + correlación [+ operación] +
hash de recibo + hash de evidencia; **`observed_at` no entra**, así que pedir
de nuevo con una fecha más reciente sigue siendo `replay`). Cada firma toma
`sequence = anterior + 1`, y el consumidor lo hace valer con su marca de agua
(`sequence-replay`).

Orden: validar todo → bloqueo → firmar → **autoverificar con
`ed.verify_act(live=True)`** → **confirmar estado en disco** → emitir. Si el
proceso muere tras confirmar, se pierde la salida pero nunca se firman dos veces
los mismos hechos; para re-atestar hace falta evidencia nueva (otro
`evidence_sha256`). Un `state.lock` huérfano tras un crash es
`custody-busy` (fail closed) y lo retira el operador del servicio. El estado
está ligado a servicio y SHA de clave (`custody-state-mismatch`); una rotación
de clave exige custodia nueva. Límite de 2048 hechos
(`custody-state-full`).

## 7. Salida cerrada

Un objeto JSON por ejecución, siempre con exactamente:

```json
{"schema":"bakata-host-agent-<verifier|observer>-result-v1","ok":false,
 "reason":"results-mismatch","detail":["interval-bound"],
 "execution_authorized":false,"attestation":null}
```

`attestation` es el acta `bakata-host-agent-act-v1` firmada (solo si `ok`).
`execution_authorized` es siempre `false`, también en el acta (`true` es
inválido para `verify_act`). `detail` son tokens, nunca texto libre; un error
inesperado produce `internal-error` sin trazas ni material de claves.

## 8. Cero red y cero escrituras externas

Los módulos no importan `socket`, `ssl`, `http`, `urllib`, `subprocess`,
`asyncio`, boto ni equivalentes (verificado por AST en los tests) y los tests
ejecutan ambas rutas con `socket` inutilizado. Las escrituras observadas por el
modelo de FS se restringen a `state.json`/`state.lock` de la propia custodia.

## 9. Cobertura de pruebas

Firma válida (ambos), hechos no coincidentes (hashes, intervalo, evidencia de
otro recibo/operación/release/correlación, recibo inválido/no canónico),
resultados honestos FAIL, clave ajena/cruzada (purpose, pin, no registrada,
semilla corrupta), revocación y ventana de validez, replay (incl. `observed_at`
más reciente), `observed_at` anterior al install/evidencia/futuro, identidad
reutilizada (propietario, verificador, host-identity, host del recibo), clave
compartida entre propósitos, manipulación del estado, cerrojo, aislamiento de
custodia (uid ajeno, marcador, modos, hardlink/symlink, indirección, root), cero
red/escrituras, salida cerrada y una prueba contra el `PosixFs` real (en POSIX
ejecuta el flujo completo; en otras plataformas comprueba el rechazo cerrado).
El modelo de FS en memoria hace las pruebas de permisos idénticas en todas las
plataformas.

## 10. Fuera de alcance / pendiente de decisión

- Creación de usuarios de SO, unit files, generación de claves y registro de
  los pines (ceremonia `offline_key_ceremony`); canal para entregar el registro
  vigente y el roster; quién produce la evidencia
  `bakata-host-agent-closeout-evidence-v1` (aquí solo se define su forma
  mínima para ligarla al recibo).
- Integración con el consumidor de cierre de Control (`release_receipt_admission`)
  y con la revocación vía registro firmado.
- Esto no cierra el gate: Full CI del SHA exacto sigue siendo obligatorio.
