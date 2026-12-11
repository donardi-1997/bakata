# Embudo comercial E2E en entorno desechable

Estado: ensayo local/CI sobre WordPress 7.1.5 y WooCommerce 11.3.1 fijados.
No es una venta real ni autoriza cobros, despachos o notificaciones a clientes.

## Componentes

| Archivo | Función |
|---|---|
| `scripts/funnel-fixtures-ci.php` | Crea un producto fijado, zona/envío sintéticos, pago offline y captura de correo en el volumen desechable. Solo corre en `localhost` con `BAKATA_CI_FIXTURES=1`. |
| `qa/funnel-e2e.mjs` | Navegador real: catálogo → producto → carrito → checkout colombiano → pago offline simulado → pedido creado. Aborta todo origen externo y escribe `qa/reports/funnel-e2e.json`. |
| `scripts/funnel-order-verify.php` | WP-CLI: verifica el pedido por CRUD/HPOS, simula la confirmación del pago, comprueba idempotencia, notificaciones capturadas, fallo de pago, reintento, duplicados, inventario y cancelación/rollback. |

Los pasos se ejecutan en el job existente `browser_commerce` (y su espejo
serial) de `.github/workflows/ci.yml`; no se añade infraestructura nueva.

## Cobertura verificada

- Pedido único con producto, cantidad, moneda COP, dirección CO-DC, envío
  sintético y total del servidor.
- Pago offline simulado con captura de correo; no se entrega a un cliente.
- Confirmación de pago: estado `processing`, `date_paid`, transacción y una
  sola reducción de stock.
- Idempotencia: repetir `payment_complete` conserva estado y stock.
- Pago rechazado (`failed`): repone stock; el reintento lo reduce una vez.
- Duplicados: un segundo pago no duplica correo ni stock.
- Cancelación: pedido cancelado y stock repuesto; nunca stock negativo.
- El checkout vacía el carrito, de modo que un reenvío no crea otro pedido.

## Límites

No prueba el gateway real de Mercado Pago ni su sandbox externo, webhooks
reales, conciliación de liquidación, entrega de Meta/WhatsApp, conciliación
del consumidor de colas BCC, sustitución transaccional del plugin Dropify,
coordinación con WordPress en PROD ni recuperación de base de datos. Un pago
`approved` simulado no demuestra ni autoriza un cobro. Las pruebas de
interrupciones y concurrencia de colas cubiertas por otras suites siguen
siendo la referencia para esos componentes.

## Ejecución local

Con Docker y un `.env` local, en un proyecto Compose propio:

```powershell
docker compose -p bakata-funnel-a3 up -d --wait db wordpress
# instalar WordPress/WooCommerce/tema/plugin (ver README) y luego:
docker compose -p bakata-funnel-a3 run --rm -T cli wp eval "core install y activaciones"
$env:BAKATA_CI_FIXTURES='1'
docker compose -p bakata-funnel-a3 run --rm -T -e BAKATA_CI_FIXTURES=1 cli wp eval ((Get-Content scripts/funnel-fixtures-ci.php | Select-Object -Skip 1) -join "`n")
$env:BAKATA_QA_BASE_URL='http://localhost:8093/'
node qa/funnel-e2e.mjs
# con el orderId de qa/reports/funnel-e2e.json:
docker compose -p bakata-funnel-a3 run --rm -T -e BAKATA_CI_FIXTURES=1 -e FUNNEL_ORDER_ID=<id> cli wp eval ((Get-Content scripts/funnel-order-verify.php | Select-Object -Skip 1) -join "`n")
docker compose -p bakata-funnel-a3 down -v
```

## Bloqueos para la primera venta real

- Pasarela Mercado Pago: falta selección/credenciales sandbox autorizadas,
  validación del método en checkout Blocks/HPOS, webhook real, conciliación
  y reembolsos. Depende de proveedor y del propietario.
- PROD: backup/restore remoto, resolución formal del control de seguridad,
  autorización IAM/S3, ventana y coordinación con WordPress/Dropify.
- Operación: cron selectivo clasificado, monitoreo, textos legales y
  tarifas de envío comerciales aprobadas.
