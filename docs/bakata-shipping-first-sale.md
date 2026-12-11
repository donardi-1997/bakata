# Bakatá — validación inicial de envíos y economía unitaria

Fecha: 2026-12-11. Alcance: preparación comercial; no autorización de cobro, publicación ni despacho.

## Evidencia del entorno activo
SSM b95a6eb4-84e9-4b47-880b-24e753c6125e SUCCESS, solo lectura. Moneda COP. Métodos estándar flat_rate, free_shipping y local_pickup disponibles; cero zonas configuradas. Dropify y Woo Mercado Pago activos como plugins; los siete gateways están deshabilitados. Coming soon sigue activo. Producto 26 y variante 33 sin peso registrado; dimensiones del padre vacías; variante 33 sin costo individual registrado. No se modifica configuración.

## Tarifas verificadas y supuestos
Mercado Pago Colombia publica para Checkout: inmediata 3,29% + COP 800 + IVA; 7 días 2,99% + COP 800 + IVA; 14 días 2,79% + COP 800 + IVA. Fuente: https://www.mercadopago.com.co/herramientas-para-vender/check-out (consultada 2026-12-11). IVA general 19%: https://www.mercadopago.com.co/developers/es/docs/checkout-pro-orders/additional-settings/iva-colombia. Confirmar condiciones efectivas de cuenta, impuestos y redondeos antes de activar. Escenario de pago inmediato, no tarifa de recaudo contraentrega. No duplicar comisión de pasarela en un escenario puramente contraentrega.

Dropi explica que su cotizador usa origen, destino, peso facturable (mayor entre real y volumétrico), servicio y transportadora; muestra flete y comisión de plataforma. Fuente: https://dropi.co/funcionalidades/envios-contraentrega. No se dispone de una cotización para el SKU ni de un contrato público de tarifas. Usar cotizador de la ficha, sin crear pedido.

## Caso preliminar: cama antiestrés #26 / fuente 314656
Costo base informado 35000 COP. Precio sugerido 70000. No hay costo por variante confirmado. Hipótesis por venta: flete 15000, pauta 12000, reserva devoluciones 3000, comisión Dropi 2000, IVA sobre comisión Checkout 19%. Estos importes excepto costo base y tarifa publicada son supuestos; no usar como tarifas comerciales ni asignar inventario local.

| Precio | Comisión MP (redondeo arriba) | Contribución preliminar |
|---:|---:|---:|
| 70000 | 3693 | -693 |
| 89900 | 4472 | 18428 |

No equivale a beneficio neto; faltan posibles impuestos, retenciones y costos no incluidos. A 70000 el escenario da pérdida. A 89900, contribución 18428 COP (~20,50%). No fijar ese precio hasta revisar competencia, costo real y despacho.

## Cotizaciones necesarias (sin crear pedido)
Seleccionar variante pequeña con stock observado: Beige pequeña, SKU 1mascotascama-0, fuente variante 302403, observación previa 13 unidades (no disponibilidad actual garantizada). Obtener costo individual, bodega de origen, peso real/volumétrico o medidas y cotizar cantidad 1 sin recaudo para Bogotá, Medellín y Tunja. Registrar transportadora, fecha, destino, flete, comisión plataforma, costo proveedor, cobertura y plazo. Cotizar por separado con recaudo si se decide ofrecer contraentrega; validar devolución/rechazo. No copiar datos personales ni credenciales. Plantilla:

| Destino | Bodega | Variante | Costo proveedor | Flete | Comisión Dropi | Transportadora | Plazo | Fecha |
|---|---|---|---|---|---|---|---|---|
| Bogotá | | Beige pequeña | | | | | | |
| Medellín | | Beige pequeña | | | | | | |
| Tunja | | Beige pequeña | | | | | | |

No se configura una tarifa nacional ficticia, envío gratis ni retiro local sin capacidad real. Seleccionar cobertura piloto según cotizaciones, luego configurar y probar zonas sin venta real. Configurar Checkout Pro en QA y revisar evidencia de recuperación existente, en particular notificaciones pendientes, sin habilitar pagos de producción.

P0 multimedia sigue bloqueado; se mantiene la propuesta y las pruebas de autorización existentes. No se reintenta la operación rechazada. Progreso 7/27.
