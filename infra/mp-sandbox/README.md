# Mercado Pago Checkout Pro sandbox (isolated)

Entorno Docker **aislado y desechable** para vincular una cuenta de vendedor de
prueba y validar Checkout Pro con el plugin oficial de WooCommerce. Escucha solo
en loopback (`127.0.0.1`), no toca PROD/TEST y no ejecuta cobros reales.

## Seguridad (leer antes)

- Usa **solo cuentas de prueba** de Mercado Pago (vendedor y comprador). Nunca
  credenciales de producción.
- Los secretos viven en `infra/mp-sandbox/.env` (ignorado por Git) o en la base
  de datos desechable del sandbox. **Nunca** los pegues en chat, GitHub, BAB,
  issues, capturas ni commits.
- El plugin oficial obtiene y guarda sus credenciales mediante su flujo nativo
  de vinculación (OAuth). No copies tokens a mano.
- Si sospechas filtración: revoca la aplicación de prueba en Mercado Pago,
  destruye el sandbox y rota los valores.

## 1. Preparar `.env`

```powershell
cd infra/mp-sandbox
Copy-Item .env.example .env
# Genera cada valor y edítalos SOLO en .env:
python -c "import secrets;print(secrets.token_urlsafe(24))"
```

`WP_URL` debe ser loopback (`http://127.0.0.1:<puerto>`); el bootstrap rechaza
cualquier dominio real.

## 2. Levantar WordPress + WooCommerce + plugin oficial MP

```powershell
docker compose up -d db wordpress
docker compose run --rm --entrypoint sh cli /bootstrap.sh
```

Instala WordPress, WooCommerce `11.3.1`, `woocommerce-mercadopago` `8.11.0`,
moneda COP, país CO y HPOS. No imprime contraseñas. Tarda unos minutos la
primera vez.

## 3. Vincular el vendedor de prueba desde el navegador

1. Abre `http://127.0.0.1:18082/wp-admin` e inicia sesión con el usuario de
   `.env`.
2. **WooCommerce → Ajustes → Pagos → Mercado Pago → Conectar/Configurar**.
3. Inicia sesión en la ventana de Mercado Pago con la cuenta **vendedora de
   prueba** (sandbox Colombia) y aprueba la vinculación.
4. Verifica que el panel indique modo de prueba/sandbox y que las credenciales
   de producción estén ausentes. No las copies a ningún otro sitio.

Comprador de prueba: créalo en el panel de desarrolladores de Mercado Pago y
usa su correo en un navegador incógnito durante el checkout.

## 4. Matriz de validación Checkout Pro

| Escenario | Cómo | Evidencia esperada (sanitizada) |
|---|---|---|
| Aprobado | Tarjeta de prueba aprobada del sandbox | Preferencia creada, redirección, pago `approved`, pedido Woo `processing`, stock descontado una vez |
| Rechazado | Tarjeta de prueba rechazada | Pago `rejected`, pedido no pagado, mensaje sin culpar al cliente |
| Pendiente | Medio con pago pendiente | Pago `pending/in_process`, pedido `on-hold`, sin mensaje de “pagado” |
| Cancelación | Cancelar en la pasarela | Pedido no paido/cancelado; no marcar como pagado |
| Reembolso | Reembolsar en el panel MP sandbox | Pedido `refunded` solo tras el estado real; sin prometer plazo/monto |
| Webhook duplicado | Reenviar la misma notificación | Una sola transición; sin doble nota ni doble stock |
| Fuera de orden | Enviar evento viejo después del nuevo | El estado no retrocede |
| Firma inválida | Notificación alterada | Rechazo 403; no cambia el pedido |
| Conciliación | Comparar pago MP vs pedido Woo | Estado y total consistentes o diferencia reportada |

La **URL de retorno no es prueba de pago**: el estado se confirma por webhook y
por el pedido WooCommerce/HPOS, nunca por la pantalla de retorno.

Evidencias: capturas con datos sensibles enmascarados, IDs de pedido sintéticos
y salidas de estado. No incluyas tokens, correos reales ni datos de tarjeta.

## 5. Consultar estados y conciliación

```powershell
docker compose run --rm --entrypoint sh cli -c 'wp wc order list --user=1 --fields=id,status,total --format=table'
docker compose logs --tail=100 wordpress
```

No ejecutes la cola de Action Scheduler ni cobros reales.

## 6. Cierre y revocación

```powershell
docker compose down -v
```

Después revoca la aplicación de prueba en el panel de Mercado Pago. El sandbox
se destruye por completo (volúmenes incluidos).

## Limitaciones

- Sandbox simulado por Mercado Pago; no demuestra dinero real, red de producción ni permisos AWS.
- La aceptación del módulo y el candidato comercial corresponden a A3.
- A6 no puede registrarse en BAB (solo A1-A5); la coordinación va por el issue #516 y A3/A4.
