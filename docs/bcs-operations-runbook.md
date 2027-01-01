# BCS — Runbook operativo

Aplica a Bakatá Customer Service sobre `bakata-core` (WordPress/WooCommerce) y
al plano asíncrono AWS opcional (`infra/bcs/`). No sustituye el plan GO/NO-GO
(`docs/bcs-go-no-go.md`).

## 1. Estado y salud

- Panel: WordPress Admin → Bakatá Intelligence → **Conversaciones**
  (`bakata-bcc-inbox`, capability `manage_woocommerce`). Secciones: Chats,
  Automatizaciones, Respuestas frecuentes, Plantillas, Estado y conexión y Ajustes.
- Salud agregada: `Runtime::health()` reporta inbox muerto, outbox
  fallido/ambiguo y breaker. Una alarma se dispara con
  `bakata_bcc_alert` cuando `ok=false`.
- Proyección para Control: opción `bakata_bcs_control_projection` (agregada,
  sin PII) según `docs/bcs-control-contract.md`.

Lecturas útiles (solo operador autorizado, nunca en logs públicos):

```sql
SELECT status, COUNT(*) FROM wp_bakata_bcc_inbox GROUP BY status;
SELECT status, COUNT(*) FROM wp_bakata_bcc_outbox GROUP BY status;
SELECT k, n, expires_at FROM wp_bakata_bcc_counters;
```

## 2. Pausa, reanudación y desactivación

| Acción | Mecanismo |
|---|---|
| Pausar una conversación | Chats → abrir el chat → «Pausar» (modo `paused`) |
| Tomar control humano | «Tomar chat» (modo `human`); asigna a quien lo toma. «A cargo de» lo asigna a otra persona |
| Devolver a IA | «Devolver a la IA» (modo `ai`, sujeto a políticas) |
| Cerrar un chat | «Cerrar chat»; si el cliente vuelve a escribir se abre uno nuevo |
| Pausar una automatización | Automatizaciones → «Pausar»; cancela sus ejecuciones pendientes |
| Apagado de emergencia | `BAKATA_BCC_KILL_SWITCH=true` en `wp-config` u opción `bakata_bcc_kill_switch=1` |
| Desactivar envío | `live_send=false` |
| Desactivar campañas | `campaigns=false` |
| Desactivar IA externa | `ai_external=false` |
| Desactivar escrituras de pedido | `order_writes=false` |
| Auto-respuesta | `auto_reply=false` (por defecto); aun activa solo **encola** y el Dispatcher aplica consentimiento, ventana, presupuesto y breaker |

Las respuestas del agente se guardan como borradores `suggested` en el historial;
un operador puede revisarlas antes de que exista cualquier envío.

El kill switch gana sobre todas las banderas. Verificar el estado en la
pantalla de configuración después de cambiarlo.

## 2b. Automatizaciones

- Se dibujan en Automatizaciones: un disparador (llega un mensaje, chat nuevo, cliente
  esperando, etiqueta, pedido, envío) y pasos conectados (condición, esperar, responder, enviar
  plantilla, etiquetar, cambiar quién atiende, cerrar, avisar al equipo).
- «Probar» simula con un ejemplo: no envía ni cambia nada. «Ejecuciones» muestra las 30
  más recientes, su recorrido y por qué se detuvieron.
- Las ejecuta el mismo worker de colas. Sus mensajes entran a la cola normal y pasan todos
  los controles: interruptor de emergencia, envío real, 24 h, consentimiento, bajas,
  horario y plantillas permitidas.
- Una automatización incompleta no se puede activar. Lo que hace una no dispara otra.
- Si una persona atiende el chat, las automatizaciones que inicia un mensaje no le
  responden al cliente, pero sí hacen lo interno (etiquetar, avisar). En un chat en pausa
  no sale ninguna respuesta automática.
- Freno de bucles: 15 respuestas automáticas al mismo cliente en 10 minutos pasan el chat a
  una persona, y nada automático vuelve a responder ahí hasta que alguien cambie quién lo
  atiende. Los avisos de pedidos no cuentan y siguen saliendo.
- «Un cliente lleva esperando» vuelve a mirar antes de cada paso: si alguien ya respondió,
  no hace nada más. Un pedido avisa una sola vez por estado.
- Un fallo pasajero se reintenta dos veces, con un minuto entre intentos; después la
  ejecución queda «Se detuvo». Un aviso por correo que no salga no detiene el resto.

## 2c. Campañas y permiso para ofertas

**De dónde salen los clientes.** La compra (página por bloques), el registro y la cuenta
preguntan si la persona quiere ofertas por WhatsApp. La casilla nunca viene marcada. Si la
marca y el número sirve, se guarda el número cifrado con el origen, la fecha, quién lo dio y
el texto exacto que aceptó. Sin marcarla no se guarda nada. En su cuenta la persona ve qué
números reciben ofertas y puede dejar cada uno, también si la tienda ya no pregunta.

La casilla aparece solo si se cumple todo esto; Ajustes y Campañas dicen qué falta:

- «Preguntar a los clientes…» está activo en Ajustes (lo está de fábrica).
- Hay una política de privacidad publicada y elegida en Ajustes → Privacidad de WordPress.
  WordPress sugiere un párrafo para ella en su guía de privacidad.
- Existe `BAKATA_BCC_HASH_KEY`. **No la cambies después:** con otra clave los números y las
  bajas guardadas dejan de reconocerse.

**Para que una campaña salga** hacen falta `live_send=true` y `campaigns=true` (se cambian en
la configuración, no en el panel), una plantilla de marketing aprobada por Meta y la
validación legal de los textos. Con algo de eso apagado se pueden dejar borradores.

**Cómo sale.** Al confirmar, el worker alimenta la cola solo con los lugares que dejan libres
las respuestas a clientes, en tandas de 20, y en la cola esas respuestas salen primero. Cada persona la recibe una sola vez aunque el
proceso se reinicie. Queda «En espera», y sigue sola, cuando:

| Motivo | Qué hacer |
| --- | --- |
| Fuera del horario de atención o festivo | Nada: sigue al abrir |
| Se alcanzó el monto mensual | Subirlo en Ajustes; no se pierde a nadie |
| Meta no permite escribir a más personas hoy | Nada: sigue cuando lo permita |
| Meta pausó la plantilla | Revisar su calidad en Meta y sincronizar |

El tope diario de Meta (250 personas en cuentas nuevas) se lee al sincronizar Plantillas. Las
campañas usan hasta el 90 % y dejan el resto para avisos de pedidos.

**Detener.** «Detener» en la campaña cancela lo que no ha salido y espera al mensaje que ya
iba en camino (hasta 20 s): después de decir «detenida» no sale ninguno. «No enviar después del» hace
lo mismo al terminar ese día. `campaigns=false` retiene también lo que ya estaba en la cola. El
interruptor de emergencia detiene todo.

**Bajas.** Sirven BAJA, STOP, «Detener promociones» y otras frases completas, con o sin tildes
y signos, y la opción de WhatsApp para no recibir ofertas (error 131050). Quien se dio de baja
por WhatsApp solo vuelve si escribe SUSCRIBIR: un formulario no lo vuelve a inscribir, porque
cualquiera puede escribir un número ajeno. Un «sí quiero» en un chat no es un permiso.

**Cuando alguien responde**, el chat muestra la promoción que recibió, con su fecha. Las cifras
de cada campaña se conservan aunque la limpieza automática borre los mensajes viejos.

## 2d. Asistente: qué responde

Responde con reglas y con lo que está publicado en la tienda; no usa IA externa ni envía datos a
nadie. Con `auto_reply=false` (de fábrica) solo deja borradores.

| Preguntan por | De dónde sale la respuesta |
| --- | --- |
| Productos, precio, ofertas, colores, tallas, existencias | WooCommerce, al momento |
| Detalles («¿cuánto pesa?», «¿se lava?») | El texto de la ficha. Si no lo dice, ofrece una persona |
| Comprar | Un enlace que deja en el carrito exactamente lo pedido, aunque se abra dos veces |
| Pedidos | El pedido, solo con dos pruebas: teléfono, correo, apellido o código postal |
| Envíos, pagos, cambios y garantía | Los textos de Ajustes. Vacíos, dice que una persona lo confirma |
| Otras | Respuestas frecuentes, tal como están escritas. Si el mensaje trae además otra pregunta («¿cuánto demora y cómo pago?»), responde las dos |

**Qué escribir antes de encenderlo:** los tres textos de Ajustes → «Lo que la IA responde». Son lo
que más preguntan y nadie más los sabe. Los plazos deben ser los mismos que publica la tienda.

**Fichas.** Lo que falta en la ficha no lo puede responder. Conviene que diga medidas, peso,
material, qué incluye y con qué es compatible. El título de un anuncio debe llevar el nombre del
producto: así reconoce de qué habla quien escribe «quiero más información».

**Cuándo pasa a una persona:** si la piden; reclamos y cobros; algo dañado, equivocado o
incompleto; entregas; cambios, devoluciones y cancelaciones; corregir un pedido; compras al por
mayor; pedidos por el chat; problemas con la página; otro idioma; o tras varios mensajes sin
entender. El chat queda «Espera a una persona» con el motivo, sale un correo a quien
administra el sitio y el asistente calla hasta que alguien lo devuelva a la IA o cierre el chat.
También funciona cuando solo prepara borradores. Si el correo no pudo salir, la auditoría guarda
`handoff.notice_failed` con el número del chat: revisar el correo del sitio.

**Lo que nunca hace:** decir un precio, descuento o plazo que no esté publicado; mostrar borradores
u ocultos; dar datos de otra persona; decir «sí» a una pregunta que no entendió completa; decir que
un pedido se entregó porque la tienda lo tiene en «Completado» (eso solo lo dice la casilla Envío);
escribir en un chat que alguien del equipo acaba de tomar.

**Límites.** No escucha audios ni ve fotos: lo dice y pide que lo escriban. Lee los primeros 1.000
caracteres. Los productos nuevos se encuentran al guardarlos; precio y existencias se leen siempre
al responder. En tres exámenes con 158 preguntas reales de compradores (de fichas públicas de otra
tienda) que nunca había visto, calificados a mano a la primera, respondió bien 93, a medias 26 y mal 39.
Esas causas se corrigieron después, sin medir otra vez con preguntas nuevas: la cifra de hoy puede ser
mejor, pero no está medida.

## 2e. Envíos con Dropi

**El plugin de Dropi no avisa a la tienda.** Las versiones 4.7.3 y 5.54 crean el pedido en Dropi y
guardan su número, pero no traen la guía ni el estado. Mientras no haya otra conexión, hay que
copiarlos en el pedido.

1. En WooCommerce → Pedidos → el pedido, casilla **Envío**: número de guía, transportadora y cómo va.
2. Al guardar salen los avisos que estén activos en Automatizaciones, y el asistente ya responde con
   ese dato. Guardar otra vez no repite el aviso; una segunda novedad u otro número de guía sí avisan.
   Con todo detenido no sale nada: el aviso queda pendiente hasta que el pedido se vuelva a guardar.

Automatizaciones trae una idea por etapa: ya tiene guía, va en camino, en una oficina, resolver una
novedad, preguntar si llegó bien y se devolvió. Si el cliente escribió en las últimas 24 h recibe un
texto; si no, hace falta una plantilla de servicio aprobada por Meta. Solo llegan a clientes que ya
tienen un chat.

**Para conectar otra herramienta:** la API de WooCommerce sirve igual. Campos del pedido:
`shipping_guide`, `_bakata_carrier` y `_bakata_shipping_stage` (`guide`, `transit`, `office`,
`problem`, `delivered` o `returned`; `none` si aún no sale).

## 2f. Archivos que envían los clientes

**Dos ciclos, ningún cruce.** El worker de `bakata_bcc_worker` procesa el inbox, los envíos y las
automatizaciones; al procesar el mensaje deja la fila de `media_files`, pero ya **no crea la
copia privada de Chats**. Una entrada CLI aparte, `wp-content/plugins/bakata-core/bin/bcc-media.php`, carga
WordPress y llama a `Runtime::runMedia()` para hacer un pase de `MediaLibrary::run()`. La unidad
candidata `bakata-bcc-media.timer` la ejecuta cada minuto dentro del contenedor. No hay endpoint
público ni WP-Cron. Antes de cargar WordPress, la entrada rechaza con código 78 si quien invoca PHP
ya definió `DISABLE_WP_CRON=false` o `DOING_CRON=false`; si faltan, define ambas en `true`. En WP
6.9, `DOING_CRON` evita que `default-filters` registre `wp_cron` en `init` y, por tanto, su ejecución
en `shutdown`, aunque `wp-config` intente ponerla en `false`. Después de `wp-load`, la entrada
vuelve a comprobar `DISABLE_WP_CRON`; si no sigue en `true`, sale con 78 antes de
`Runtime::runMedia`, sin trabajo de medios. Estos archivos son un candidato local: **el timer no
está instalado en el host**.

- El pase de medios usa su propio lease `media:lease` (150 s, con dueño) y los bloqueos de la unidad
  candidata; no toma `worker:lease` ni espera al worker, y libera solo su propio lease. Si otra
  pasada de medios lo tiene, sale con 75; si el bloqueo del contenedor no se puede abrir o tomar, la
  unidad falla con 1 (`media-lock-failed`). La entrada no admite argumentos (tampoco `--help`):
  muestra el uso y sale con 64 antes de cargar WordPress. No toca inbox, automatizaciones, outbox ni campañas y no
  envía mensajes. Sin `BAKATA_BCC_ACCESS_TOKEN` no gasta intentos; el interruptor de emergencia
  detiene las descargas antes de tomar el lease.
- Imágenes, audios, videos, documentos y stickers quedan en
  `wp-content/bakata-private-media/` (carpetas 0700, archivos 0600, nombres al azar,
  `.htaccess` que niega todo), nunca en `uploads/`. Meta solo los entrega durante 7 días.
- Si la carpeta o un archivo se reemplaza por un enlace simbólico, el plugin no lee, escribe ni
  borra a través de él: el chat dice que el archivo no está disponible. Un enlace presente sigue
  contando para la cuota y no se marca como faltante; lo que quede al otro lado se revisa a mano.
- El pase planifica como máximo 60 s: el primer archivo siempre puede empezar y los siguientes
  solo si quedan 50 s para el peor caso previsto (20 s de metadatos y 30 s de descarga). Los
  tiempos reales de red no se dan por probados. Los reintentos conservan las esperas de 5 min,
  30 min, 2 h, 6 h, 12 h, 1 día, 1 día, 2 días y 2 días; si una pasada llega tarde, la espera se
  acorta para que quepan los intentos restantes antes de `created_at + sum(RETRY)`, nunca por
  debajo de 60 s. El décimo intento es el último.
- Límites: 16 MB por archivo, 1 GiB en total y siempre 3 GiB libres en el disco. Solo cuando una
  copia nueva no cabe en la cuota se revisan las filas `stored`: una cuya ruta privada validada
  falta y no es un enlace pasa a `unavailable`, conservando su mensaje, y se recalcula la cuota
  una vez. Los archivos presentes y los enlaces siguen contando. El piso de espacio libre se
  aplica igual después de esa conciliación. El chat dice si un archivo pesa demasiado, no hubo
  espacio o ya no está disponible.
- Se ven en Chats; el endpoint `admin-post.php?action=bakata_bcc_media` pide `manage_woocommerce`
  y nonce, y solo recibe el número local del mensaje.
- Ningún archivo dura más de 180 días, aunque `retention_days` sea mayor (el texto sí se conserva);
  una retención menor también aplica a los archivos.
- Se borran con el chat: la retención (`retention_days`) y el borrado de un cliente eliminan la
  fila (`media_files`) y el archivo; la tarea diaria retira los archivos huérfanos.
- No van en los respaldos (ver `docs/production.md`): después de restaurar, los chats dicen
  «El archivo no está disponible». Las instantáneas de disco de Lightsail sí los incluyen.

**Orden de activación previsto (aún no ejecutado en el host).** Primero se verifican el proxy
(`lookaside.fbsbx.com`) y la exclusión de respaldos. Después se instala el timer en modo inocuo
con la versión anterior: sin `bin/bcc-media.php` la unidad termina bien sin descargar. Solo
cuando eso está comprobado se activa la versión nueva y se verifica que toma la cola. La
migración (esquema 3) solo agrega una tabla; una versión anterior la ignora, **pero no borra los
archivos** al aplicar retención o borrar un cliente. Los mensajes recibidos antes de esta versión
no se copian.

**Reversión y limpieza.** `infra/prod4gb/install-bcc-media-timer.sh --rollback` detiene y retira
solo el timer y el servicio de medios fijados; deja `bakata-wp-cron` y las demás unidades intactos.
No mata un PHP que ya haya quedado corriendo ni vacía la cola: hay que esperar y comprobarlo. Si
la versión a la que se vuelve también descarga desde el worker, se retira primero el timer para no
tener dos consumidores. Después se revierte la release si hace falta. Los adjuntos pendientes
siguen pendientes; las filas y los archivos no se borran con la reversión. La limpieza de datos se
hace solo por retención/privacidad o revisión manual sin atravesar enlaces. Los leases de
`media:lease` caducan solos; no se borran contadores a mano ni se da por drenada la cola.

**Alcance verificado.** Las regresiones PHP usan SQLite y un reloj fijo: worker independiente,
restauración con cuota, controles de archivos presentes y enlaces, recuperación simulada al sexto
día, tiempos de reintento y leases. La prueba de la CLI usa un `wp-load` falso y procesos aislados;
no ejercita WP-Cron real. El ensayo del instalador usa systemd simulado y no toca un host. No se
ha instalado el timer en producción, no se ha hecho una descarga real de Meta ni se ha observado
un timeout real; el día 6 y las diez consultas son una simulación, no una garantía del proveedor.

## 2g. Fotos y videos que se envían desde Chats

Se adjunta una foto (JPEG o PNG, 5 MB) o un video (MP4, 16 MB). La imagen de WordPress trae PHP sin
`php.ini`: 2M por archivo y 8M por envío. `infra/prod4gb/install-chat-upload-limits.sh` los sube a
17M y 20M **solo en `wp-admin/`**, con un `wp-admin/.htaccess` en el volumen de datos (los releases
lo conservan). Lo corre la dueña como root: primero `--check`, luego `--apply`; `--rollback` lo quita.
No reinicia nada y no toca un `.htaccess` distinto del suyo. Con el archivo ya puesto, `--check` vuelve a
probar nginx y PHP y termina con error si los límites no se cumplen. Estado: **aún no ejecutado en el host**.

El worker sube el video con un plazo de 60 s y envía el mensaje con 15 s, dentro del bloqueo del envío
(120 s) y del lease (150 s). Pide a WordPress más memoria antes de subirlo. Si el resultado de la
subida o del envío es incierto, no se reenvía solo.

## 3. Incidentes frecuentes

### Meta no valida la URL del webhook
- El GET de verificación debe responder el `hub.challenge` **tal cual, como `text/plain`**. WordPress REST lo serializaba como JSON (`"123"` con comillas) y Meta lo rechazaba siempre; `Rest::servePlain` lo corrige. Comprobación: `curl -i "<URL>?hub_mode=subscribe&hub_verify_token=<token>&hub_challenge=123"` debe devolver `123` sin comillas.

### Webhook 403
- Firma `X-Hub-Signature-256` inválida o `APP_SECRET` distinto.
- Confirmar que el body se lee crudo (no reserializado) y que el secreto
  corresponde a la app Meta correcta.
- Nunca registrar el body ni el secreto.

### Webhook 400
- Payload mayor a 3 MiB, JSON inválido o evento no normalizable.
- Revisar el código de error, no el contenido del mensaje.

### Envío `ambiguous`
- Timeout o corte durante el envío: el mensaje pudo entregarse.
- **No reintentar a ciegas.** El worker nunca reenvía un ambiguo.
- Estado y conexión → «Envíos sin confirmar» lista los casos (sin payload ni contacto).
  Verifica en WhatsApp Business y elige: **Sí llegó** (queda `sent`), **No llegó**
  (queda `failed`, sin reenvío) o **Enviar de nuevo** (vuelve a la cola; puede duplicar el
  mensaje). Cada decisión queda en auditoría (`outbox.resolved`) con el operador y, en **Enviar de nuevo**, cambia el token de intento de la fila: un worker viejo no puede enviarla y los acuses del intento anterior no se atribuyen al reenvío. **Sí llegó** conserva el token, así el acuse real sigue registrándose.

### Worker de colas (inbox/outbox)
- El webhook solo guarda eventos firmados. Quien los procesa es el hook
  `bakata_bcc_worker` (cada minuto): recupera locks vencidos, procesa el inbox
  (mensajes, estados de entrega, estados de plantilla) y, solo si todos los gates
  de envío en vivo están abiertos, despacha el outbox. No crea la copia privada de Chats:
  esa espera al pase independiente de medios de la sección 2f. Si `ai_external` y `media_ai`
  están activos, el inbox sí puede descargar un archivo para analizarlo con IA; esa ruta no
  guarda la copia privada ni cambia la cola de `media_files`.
- WP-Cron solo corre con tráfico: en producción desactivá `wp-cron` por visita y
  programá un cron del sistema (`wp cron event run bakata_bcc_worker`, cada minuto).
- Un pase en curso mantiene un lease con dueño de 150 s (`worker:lease`, mayor que el lock de 120 s por fila); si otro pase llega
  antes, se omite, y solo su dueño puede liberarlo. Cada pase renueva su lease antes de cada fila y justo antes de cada envío (si lo pierde, se detiene), reclama una fila a la vez, revalida el lock justo antes de llamar a Meta y reparte 60 s entre colas: el inbox deja de iniciar trabajo a los 30 s y el outbox hasta los 60 s, procesando siempre al menos un envío, así ninguna cola deja sin servicio a la otra. El kill switch omite el pase completo.
- Un evento que falla se reprograma con backoff y pasa a `dead` tras 5 intentos
  (`Runtime::health()` lo cuenta). Solo se guarda la clase de la excepción, nunca el texto.
- `bakata_bcc_worker_attention` se dispara con fallos de inbox o envíos ambiguos nuevos.

### Reglas de envío que explican un `blocked` o un envío demorado
- Texto libre y botones solo salen dentro de las 24 h desde el último mensaje del
  cliente; si no, el intento queda `blocked` con `outside_service_window` (usar plantilla).
- Marketing y autenticación solo se encolan como plantilla.
- Fuera del horario de atención, o con `daily_message_cap` agotado si alguien lo configuró (por defecto no hay
  tope; ventana móvil de 24 h), el envío se **difiere** (`queued`, sin gastar intentos) y sale cuando se abre.
- El breaker solo cuenta throttling, 5xx y fallas de transporte; los errores de
  política por mensaje (p. ej. 131048) no lo abren.

### Prueba de concurrencia contra MariaDB real
Las suites unitarias corren en SQLite; el locking, los conteos de filas y el modo estricto de MariaDB/MySQL
solo se ejercitan con un servidor real. `scripts/bcc-mariadb-stress.php` (opt-in, no corre en CI) levanta
8 procesos worker concurrentes más un alimentador y un eraser sobre un esquema descartable y verifica:
cada fila del outbox se envía como máximo una vez, el tope diario es exacto (nunca se excede y se usa completo),
las llamadas de envío de procesos distintos nunca se solapan (exclusión del lease) y un borrado concurrente no deja
mensajes huérfanos (efectos persistidos cuyo evento de inbox ya fue borrado).

```
docker run -d --name bcc-mariadb-test -p 127.0.0.1:33306:3306 -e MARIADB_ROOT_PASSWORD=<descartable> \
  -e MARIADB_DATABASE=bcc_boot <imagen mariadb fijada en compose.yaml>
BCC_STRESS_PASS=<descartable> php scripts/bcc-mariadb-stress.php      # env: BCC_STRESS_HOST/PORT/USER/PHP_ARGS
```
Necesita `pdo_mysql`. Resultado de referencia: 120 enviados con cap=120, 80 diferidos, 0 duplicados, 0 huérfanos
con 550–750 eventos y 5–18 borrados concurrentes. Con el código previo al lock de fila del inbox el mismo
script produce 19–28 huérfanos, así que detecta la regresión.

### Envío `failed`
- Error definitivo de Meta (plantilla, ventana, número inválido, política).
- Corregir la causa y crear un nuevo intento con clave distinta; no reutilizar
  la clave fallida.

### Breaker abierto
- `breaker:open` activo tras fallos repetidos. Detener envíos, diagnosticar el
  proveedor/JWT/HTTP, esperar el cooldown y verificar un envío exitoso.

### Inbox muerto
- Evento agotó 5 intentos. Revisar el error redactado y el tipo de evento;
  reprocesar solo tras corregir la causa.

### Bloqueo de identidad
- Un contacto acumuló 5 fallos en 15 minutos (`identity:fail:<id>`).
- Verificar con el cliente por un canal previo, revisar intentos anómalos.
  No borrar el contador sin dejar evidencia; expira solo a los 15 minutos.
- Del apellido sirve el completo, el primero de dos o cualquiera de los dos después del nombre. No
  prueban nada el nombre solo, el segundo apellido solo ni un pedazo («Santa» de Santa María).

### Presupuesto de IA
- `ai_budget_micros_usd=0` o agotado: el sistema responde con reglas.
- Cuota diaria: `ai_daily_call_cap` (0 desactiva IA); contador `ai:calls:day`.
- Caché de respuestas: `ai_cache_ttl` en segundos (0 = apagada). Solo cachea texto sin correos ni teléfonos; un hit no consume cuota ni presupuesto. Claves `ai:cache:<sha256>` en la tabla `meta`.
- Circuit breaker de IA: `ai:breaker:open` tras fallos consecutivos; se cierra con
  un éxito tras el cooldown. Mientras esté abierto se usa el fallback determinista.
- Revisar gasto medido (`AiBudget::spent()`), modelos permitidos y límites.
  No ampliar presupuesto ni cuota sin autorización.

### DLQ con mensajes
- Alarma `bakata-bcs-<env>-dead-letter`.
- Revisar mensajes (operador autorizado), corregir la causa y reencolar solo
  los seguros. Los ambiguos requieren conciliación.

## 4. Privacidad

- Exportar: Herramientas → Exportar datos personales (integración nativa).
- Borrar: Herramientas → Borrar datos personales o Admin BCC → anonimizar.
- Retención: cron diario `bakata_bcc_retention` según `retention_days`.
- Supresión: STOP/BAJA se aplica antes de IA; SUSCRIBIR reanuda marketing.
- Permisos: tabla `consents`, solo se agrega. `actor` dice quién lo dio: `customer` (sin cuenta)
  o `customer:<id>`. Un número escrito en un formulario nunca enlaza el contacto con una cuenta,
  porque las exportaciones de datos confían en ese enlace.
- Los logs y auditoría no deben contener teléfonos, correos, nombres ni
  cuerpos de mensaje. La auditoría solo guarda códigos y conteos.

## 5. Despliegue y rollback

- Código WordPress: release inmutable de BPR/BCO con backup, smoke y rollback
  (ver `docs/bakata-control.md`). No editar en el host.
- Plano serverless: desplegar `infra/bcs/serverless.yaml` solo con
  `Activation=true` y artefacto inmutable aprobado; rollback desplegando
  `Activation=false` o eliminando el stack tras revisar la DLQ.
- Nunca desplegar desde un checkout sucio ni sin Full CI verde del SHA exacto.

## 6. Alertas y escalamiento

| Condición | Severidad | Responsable |
|---|---|---|
| Outbox ambiguo o inbox muerto | Alta | Operador de comercio |
| Breaker abierto o envío real fallando | Alta | Operador + Agente 1 |
| DLQ con mensajes | Media | Agente 1 / operador |
| Presupuesto de IA agotado | Media | Operador comercial |
| Intentos de identidad anómalos | Media | Seguridad / operador |

Control Bakatá recibe la proyección agregada; no recibe conversaciones.

## 7. Evidencia

Cada incidente debe dejar: fecha UTC, código de motivo, estados antes/después,
acción tomada y enlace al run de CI o ticket. Sin datos personales.
