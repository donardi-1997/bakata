# Recuperación de Bakatá con dos entornos

> **Histórico.** Producción vigente: [production.md](production.md). Este plan es para servidores que ya no existen. Respaldo actual: `infra/prod4gb/README.md`.

**Estado: NO-GO para comercio y despliegue automático.** La instancia
original fue eliminada por el propietario; este procedimiento sustituye
el plan anterior de corte y retorno a Dev. No hay sincronización en vivo
posible con el host eliminado. No tocar TEST.

| Entorno | Recurso físico | Nodo SSM | IP pública |
|---|---|---|---|
| PROD | bakata-prod-2gb | mi-071156ed6317fad48 | 98.86.5.107 |
| TEST (QA) | bakata-qa-2gb | mi-0a10430256ad6f22d | 34.197.184.42 |

AWS readback: asociación de IP histórica bakata-dev-ip a PROD verificada;
el nombre de la IP se mantiene. DNS de bakata.store y www conservado.
No hay autorización de ejecución implícita en el inventario. SSM antiguo
puede mostrar estado transitorio; no usarlo como destino ni declarar que
la instancia anterior sigue viva.

## P0 de recuperación

1. Registro BCO y propuesta de identidad actualizados; revisar Full CI,
   reconciliar rutas privilegiadas y evitar cualquier uso del destino
   eliminado. No reactivar el workflow legado.
2. IP estática reasignada, validada por readback. Firewall solo SSH al
   momento de la verificación. No equivale a publicación de la tienda.
3. TLS: con IP histórica reasignada, HTTP-01 es una alternativa a DNS-01.
   Comprobar DNS A/AAAA/CAA y el puerto 80, obtener certificado público
   para bakata.store y www.bakata.store; no copiar claves del host antiguo.
   El challenge debe exponer únicamente la ruta ACME, no WordPress.
   Revisar renovación, vhost default-deny, redirección canónica y upstream
   local estable. No habilitar tráfico de la tienda antes de los checks.
4. WordPress/MariaDB: el ensayo aislado no constituye instalación
   pública. Verificar consistencia, configuración y mounts exactos,
   HTTPS/admin/medios y aislamiento de pagos, pedidos, Dropi, cron y
   otros productores. Revisar pérdida potencial de cambios posteriores
   a la fuente disponible antes de recibir nuevas escrituras.

## Recuperación de datos

Backup externo de origen del 2026-12-08 08:01 UTC y snapshot disponible
bakata-prod-migration-20261208-baseline del 2026-12-08 21:32 UTC.
El snapshot no prueba consistencia de aplicación; no asumir que contiene
todas las escrituras. Conservar ambos. La restauración local verificada
de PROD es una evidencia separada, no una sincronización final.
El retorno por IP a Dev ya no es posible. Reversión mediante restauración
aislada comprobada y reconciliación de datos; nunca sobrescribir a ciegas
una base que recibió escrituras nuevas. Si es necesario reconstruir desde
snapshot, hacerlo en un entorno temporal separado y con aprobación.

Broker, Roles Anywhere, Intelligence, lector Dropi, backup remoto
recurrente y automatizaciones no indispensables permanecen fuera del
bloque P0 y deshabilitados donde corresponda. No recibir pagos, publicar
productos ni enviar pedidos por el hecho de recuperar HTTPS.

## Vhost preparado, no instalado

`infra/nginx/bakata-prod.conf` define HTTP-01 mediante webroot, redirección
canónica, rechazo de SNI desconocido, TLS 1.2/1.3, proxy exclusivamente
127.0.0.1:8080 y reemplazo de cabeceras Forwarded/X-Forwarded-For/Proto.
Prueba local en sandbox, con puertos loopback efímeros, certificado sintético
y upstream HTTP desechable: nginx -t, redirects, HTTPS proxy, rechazo SNI,
protección de wp-config.php y dotfiles, cabeceras y fixture ACME correctos.
No es prueba del WordPress real ni certificado público. El listener 8080
no existe aún en PROD; no usar IP dinámica de contenedor. Antes de instalar,
revisar conflicto de default_server, certificado y renovación, establecer
upstream local estable y comprobar aislamiento. El firewall 80/443 sigue
cerrado. No exponer comercio hasta reconciliar los datos.

## Upstream local persistente — diseño para aceptación

La publicación Docker sobre una red internal fue declarada por Docker pero
inaccesible en el ensayo desechable (SSM d54511a2-b3c8-4754-bf81-3704023ae136).
La prueba TLS temporal sobre el IP interno observado pasó (SSM
 a714e345-4d87-4dbc-a8b9-9799020180af). No usar ese IP como constante.
La propuesta mantiene Nginx en 127.0.0.1:8080 mediante socket activation
con systemd-socket-proxyd, sin modificar los contenedores. Resolver root
oneshot consulta solo campos permitidos de Docker; valida el par WP/DB,
red internal, subnet, endpoints, imágenes y mounts. Escribe binding efímero
en /run; proxy DynamicUser no consulta Docker ni credenciales.

**No instalar ni habilitar hasta Full CI del SHA exacto y prueba privada.**
La relación BindsTo cubre parada de Docker y del servicio de preparación,
no eventos de recreate individuales. Antes de modificar/recrear WP o DB,
detener Nginx, socket, proxy y preparación; volver a resolver y validar antes
de exponer. No habilitar restart automático de contenedores sin reconciliar
este ciclo de vida. El binding no autoriza comercio, ni demuestra ausencia
de datos desactualizados. Red y volúmenes continúan intactos.

SSM f69c9db7-60f2-49cd-93f1-c79762162fc7 Success/0 comprobó constantes
runtime DISABLE_WP_CRON, WP_HTTP_BLOCK_EXTERNAL, DISALLOW_FILE_MODS,
AUTOMATIC_UPDATER_DISABLED verdaderas y environment staging; broker/socket
inactivo, censo inactivo; no sustituye revisión de gateways, endpoints,
colas, datos ni autorización de publicación. Firewall solo SSH22.

## Renovación ACME y arranque ordenado

SSM 9afa7cba-861e-4b66-a4fb-576b259b60a4 Success/0: fixture webroot
servido por ambos dominios y redirección HTTP verificada. Certbot 2.9.0
reconfigure --webroot realizó renovación de prueba y persistió configuración
(SSM 359d956b-8694-44c4-80d7-08ebe826a2b2 Success/0); fingerprint del
certificado vigente idéntico. TCP80 abierto solo para la prueba y cerrado
(readback solo SSH22; operaciones 2ddea233-7f04-42e9-8d55-623482e8350d y
7e24eb36-98ae-45ea-96c3-50a25910c929 Succeeded). El timer permanece disabled:
necesita puerto 80 accesible y Nginx persistente. Hook específico para la
lineage bakata.store preparado, todavía no instalado ni probado.

Diseño de arranque: docker → runtime → resolver → socket → nginx. El runtime
fija los IDs exactos observados, imágenes, volúmenes, red interna y política
restart=no; no crea contenedores ni habilita egress. Comprueba MariaDB con
healthcheck.sh --connect --innodb_initialized antes de iniciar WP. Espera
HTTP 200 privado y validación del resolver. Si falla, para en orden inverso
solo los contenedores que inició. La parada planificada baja WP antes que DB.
No habilitar socket en sockets.target (evita ciclo con servicios Docker);
Nginx arrastra la cadena desde multi-user. Antes de instalar: Full CI exacto,
validación de unidades en host, ensayo stop/start y reboot con firewall web
cerrado. No afirmar recuperación automática hasta observar un reboot real.
La recreación individual requiere parar Nginx y la cadena, revisar IDs y
contrato; no se permite reconstrucción automática ni actualización comercial.

## Prelaunch: disponibilidad del dominio sin comercio

SSM 9f20c8dd-002b-47f9-98d2-ecca495a60ac Success/0 deshabilitó
exclusivamente `woo-mercado-pago-basic` y checkout invitado (yes → no).
Lectura fresca confirmó los siete gateways deshabilitados y checkout
invitado false; homepage privada 200. Se conservan otros campos del
gateway sin exportarlos; no se eliminaron credenciales ni pedidos.
Para revertir, requiere aprobación comercial y verificación de estado,
no reactivar automáticamente opciones históricas.

SSM 5e40a282-385b-499d-a4ef-44283e6c7064 Success/0 clasificó 14
acciones pendientes: 2 Action Scheduler, 2 cachés de conteo, 1 lote
administrativo de pedidos y 9 mantenimiento WooCommerce (cancelación
de impagos, logs, privacidad, rate limits, sesiones, GeoIP, ofertas,
telemetría y wrapper diario). No se ejecutaron ni borraron. No inferir
ausencia total de callbacks a partir de ese inventario. Cron y egress
bloqueados permanecen. Recibo restore local sin deriva.

La nueva configuración `infra/nginx/bakata-prod-prelaunch.conf` separa
listeners IPv4 explícitos: 172.26.0.229 es el destino público detrás de
Lightsail, sirve únicamente HTML estático root GET/HEAD y desafío ACME;
otras rutas HTTPS reciben 503 (métodos de escritura en root denegados).
127.0.0.1 conserva el vhost WP privado para pruebas autorizadas. No
depende de cabeceras del cliente, no tiene proxy ni PHP en el listener
público, no añade credenciales, no expone wp-admin ni callbacks.
La página tiene noindex, no-store, CSP y no recopila datos.
Conservar el vhost anterior, pero **nunca habilitar ambos simultáneamente**.

Antes de publicar: Full CI exacto, ensayo de ambos listeners con
certificado vigente, prueba de rutas y métodos negativos incluidas
cabeceras Host/X-Forwarded-For, validación de ACME, inspección de la
configuración efectiva y rollback con firewall cerrado. Solo después
habilitar HTTP/S y verificar externamente la página informativa y
bloqueo de WordPress; revertir firewall si falla. Habilitar timer
Certbot con webroot y hook ya probados. Esto no es lanzamiento comercial:
datos posteriores al backup de origen no reconciliados, checkout/API
comercial no autorizados, broker/lector apagados. No se toca TEST.
