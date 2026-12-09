# Candidato MP 8.11.0 — indisponibilidad de credenciales

Estado: **quarantined candidate**, no instalado en PROD/TEST. No se certifican
pagos, credenciales sandbox ni webhooks reales.

## Decisión de extensión

El SDK no expone un hook para capturar el fallo justo al construir el aviso.
No se intercepta globalmente HTTP ni se reemplaza el registro de gateways:
eso afectaría rutas de cobro innecesariamente. Se reutiliza el patrón existente
de candidatos externos generados desde una distribución exacta, como Dropify.
Se versiona solo el generador y sus pruebas, nunca dependencias instaladas.

`scripts/patch_mp_admin_outage.py` exige ZIP oficial SHA
`07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989`,
contextos exactos y salida nueva exclusiva. Produce un ZIP determinista y no
ejecuta WordPress, Docker, red ni instalación.

Cambios únicos:

1. `Seller::isExpiredPublicKey`: 200 mantiene no-expirada, 401 mantiene
   expirada; otro estado es **desconocido** mediante excepción, no éxito.
2. `AbstractGateway::getCredentialExpiredNotice`: captura solo
   `TransportException`, muestra “no se confirmó el estado; no habilitar pagos”
   y retorna antes de escribir el transient de resultado válido/expirado.
3. `IntegrationWebhook::getRedirectUrlBasedOnCredentialsState`: ante el mismo
   estado desconocido dirige a settings, nunca a `link_updated=true`.
   El settings general ya captura la excepción y presenta fallo de carga.

No se modifica el transporte, TLS, allowlist, credenciales, gateways habilitados,
procesamiento de pagos/reembolsos, recepción de webhooks ni transacciones.
Un error de programación distinto a TransportException no se oculta.

## Regresiones de arranque real, sin proveedor

```sh
BAKATA_MP_OUTAGE_TEST=1 \
BAKATA_WOO_ZIP=/ruta/woocommerce.11.3.1.zip \
BAKATA_MP_ZIP=/ruta/woocommerce-mercadopago.8.11.0.zip \
python3 scripts/test_mp_admin_outage_sandbox.py MercadoPagoOutageSandbox
```

WP 7.1.5, Woo 11.3.1, MP 8.11.0, MariaDB e imágenes locales fijadas; nueva red
interna sin puertos publicados. Credenciales sintéticas, no reales, contraseña
admin aleatoria en memoria. Todos los HTTP salientes son interceptados en MU,
mail y cron están bloqueados; respuestas 200/401 solo son fixtures del test.
El parche candidato NO fabrica respuestas HTTP.

Primera ejecución aprobada: 1/1 en 100.774 s:

```json
{
  "upstream_gateway_http": 500,
  "candidate_http": {
    "timeout": 200, "dns": 200, "tls": 200, "blocked": 200,
    "429": 200, "500": 200, "401": 200, "200": 200
  },
  "main_admin_http": 200,
  "blocks_boot": "ok",
  "candidate_sha256": "789cb8aa1ae8f83c331f965585aee4ce084e7485b02afdc3b6a7ce7fa5deddf0",
  "payments_certified": false,
  "prod_changed": false
}
```

HTTP administrativo 200 no significa respuesta de pago aprobada: el test exige
aviso de estado desconocido y ausencia de transient para fallos. La suite se
amplió para comprobar también cache diferenciada 401/200, constructor/resolución
real de BasicBlock, credenciales inalteradas y cero pedidos; adjuntar su
resultado definitivo: **1/1 aprobado en 108.800 s**. Log local:
`%TEMP%/opencode/agent3-mp-outage-final.log`. El primer fallo diagnosticado tras parchear fue un
redirect administrativo de activación de un solo uso: el test lo consume sin
seguir URLs externas ni reenviar cookies. No se ignoran redirects repetidos.

Se comparan **todas las entradas del ZIP** contra el original para demostrar
que solo esos tres PHP cambiaron. Eso verifica este artefacto candidato; no
certifica el árbol histórico completo de PROD.

Se encontró y corrigió también una diferencia de metadatos ZIP Windows/POSIX:
el generador fija `create_system=3`. El candidato creado en Windows produjo el
mismo SHA `789cb8aa…` probado en WSL. Los tres PHP del candidato pasaron lint.
Artefacto conservado fuera de Git:
`%TEMP%/opencode/mp-admin-outage-canonical.zip`; no se instaló.
Fast tras sincronizar con main: `35 pass, 3 skip, 0 fail`. La fixture usa ahora
prefijo de sandbox propio `bakata-sbx-<id>-prod`, conforme al toolkit actualizado;
no detiene recursos de otros agentes. Su ejecución pesada es opt-in y debe
tomar un cupo local del toolkit. Full CI no ejecuta automáticamente esta prueba
con ZIPs locales: no confundir el gate general con su cobertura específica.

## Integración y GO/NO-GO

**NO-GO para despliegue comercial.** El ZIP generado ya no es byte a byte el
oficial aunque conserve la versión upstream. Registrar explícitamente su
procedencia y hash de candidato y proponer el cambio upstream.

Agente 1 debe incluir el artefacto en el staging/manifiesto compuesto existente,
verificar bytes efectivos y preparar mount/recreación/rollback revisados.
Hoy core/tema son binds inmutables, pero MP vive fuera de ellos: no copiar este
ZIP al plugin activo ni añadir instalación mutable ad hoc para aparentar que
la release lo consume. No crear un sistema de releases paralelo.

Mantener los gateways apagados. El candidato hace usable la administración
durante la caída; no garantiza que pagar funcione con el proveedor caído.
Se requieren pruebas sandbox reales de aprobación/rechazo, firma, duplicados,
reintentos, conciliación, fallos de red, checkout colombiano y stock, además de
validación de permisos y egress restringido. No dar GO con estas fixtures.

La ventana de runtime sigue siendo única, coordinada A1/A2 y explícitamente
aprobada; `deploy_enabled=false`, `activation=false`, sin cambios PROD/TEST.
