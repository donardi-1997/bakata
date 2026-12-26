# Dos precios según el medio de pago

Un producto simple puede tener dos precios: el de WooCommerce, que es el de **pago contra entrega**, y uno menor de **pago anticipado** (pasarela cuyo id empieza por `woo-mercado-pago-`). Quien decide cuánto se cobra es el servidor, según el medio de pago realmente usado; el navegador nunca envía un precio. Los pedidos de la dueña: «99.900 contra entrega», «el envío va incluido». Los 89.900 de pago anticipado son una propuesta que nadie objetó. Esto es la regla probada en local; no abre nada en producción (la configuración de pasarelas, envíos y la guardia es otra tarea: `odd/tasks/payment-prices.md`, T3).

## Regla

- Precio de pago anticipado: campo opcional junto al precio normal en el editor del producto (Bakatá Core, `src/Payments/PrepaidPriceAdmin.php`). Se guarda solo con permiso de edición del producto y nonce; debe ser un número entero de pesos, mayor que cero y menor que el precio activo (el de oferta si hay oferta). Si no cumple, se rechaza con un aviso en español y se conserva el valor anterior.
- Si el medio de pago es prepago, el carrito agrega una sola línea negativa, «Ahorro por pago anticipado»: (precio activo − precio de pago anticipado) × cantidad, por cada producto que lo tenga. Nunca es negativa ni se aplica dos veces. Con oferta cuyo precio no supera el de pago anticipado, no hay ahorro.
- Productos sin precio de pago anticipado se comportan como siempre.
- Los ids prepago están en un solo lugar: `PrepaidPrice::prefixes()`, filtrable con `bakata_prepaid_gateway_prefixes`.
- En el editor, la ayuda en vivo (`prepaid-price.js`) solo cuenta la oferta si sus fechas la hacen vigente hoy; si no puede saberlo (fechas a menos de un día de hoy, por la zona horaria) calla. Vale lo que valida el servidor.
- Todo el dinero se calcula en enteros de COP (`src/Payments/PrepaidPrice.php`, sin WordPress; prueba: `scripts/test-prepaid-price.php`).
- La línea se guarda en el pedido, así que reembolsos y correos la muestran. Antes de cobrar, `PrepaidPriceCart::reconcileOrder` (`woocommerce_store_api_checkout_order_processed`) la ajusta si no coincidiera con el medio del pedido.

## Cómo se entera el servidor del medio elegido (WooCommerce 11.3.1)

Interfaz nativa del Checkout block; no hace falta `extensionCartUpdate`:

- Al cambiar de medio, el bloque envía `POST /wc/store/v1/checkout?__experimental_calc_totals=true` con `{"payment_method": "<id>"}` (observado en el navegador). `src/StoreApi/Routes/V1/Checkout.php:417` (`get_route_update_response`) guarda `chosen_payment_method` en la sesión (`:504-509`) y recalcula totales (`:447`); el bloque redibuja con el carrito nuevo.
- Al confirmar, `process_order` (`Checkout.php:576`) calcula totales en `:608` **antes** de fijar el medio en el pedido (`Utilities/CheckoutTrait.php:373-377`). Por eso Core toma el medio de la propia petición (`rest_request_before_callbacks`) y, sin él, el de la sesión.
- Sin ninguna elección todavía (por ejemplo, Mercado Pago es el único medio activo), se usa el que WooCommerce preselecciona: `Utilities/PaymentUtils.php:92` (`get_default_payment_method`), así el primer total ya es correcto.
- Se cambia solo `payment_method` en la petición de confirmar y el navegador mostraba el otro total. Comportamiento real, probado en `qa/prepaid-price.mjs`:
  - Mostraba pago anticipado (89.900) y se envía contra entrega: `validate_order_totals` (`Checkout.php:1207`, parámetro `expected_total`) responde 409 con `woocommerce_rest_checkout_total_mismatch`, antes de crear pedido y sin intentar ningún pago.
  - Mostraba contra entrega (99.900) y se envía pago anticipado: WooCommerce solo rechaza cuando el total del servidor es **mayor**; aquí es menor, así que el pedido se crea y se cobra 89.900 con la línea de ahorro. Es el precio correcto del medio realmente usado.
- Medio preferido que no está disponible en el pago (por ejemplo, contra entrega no disponible para el envío elegido; el producto lo ofrece porque la pasarela está habilitada): la preferencia solo se guarda si el pago ofrece ese medio ahora (`availableGatewayForKind`). El servidor usa el medio de la sesión solo si está disponible; si no, el que WooCommerce preselecciona, y si tampoco, el primero ofrecido (`PrepaidPrice::methodUsed`). El bloque hace lo mismo, así que medio, total y pedido guardado coinciden (probado ocultando contra entrega, y contra entrega más transferencia).

## Pagar un pedido que ya existe

Un pedido pendiente o fallido que lleva la línea «Ahorro por pago anticipado» solo se puede pagar con una pasarela prepago: nunca con contra entrega al precio menor. `PrepaidPriceCart::gatewaysForExistingOrder` filtra `woocommerce_available_payment_gateways` (la regla pura es `PrepaidPrice::gatewaysForOrder`). El pedido sale de la ruta `/wc/store/v1/checkout/<id>` ya vista en `captureRequest`, o de la variable `order-pay` de la página clásica `/checkout/order-pay/<id>`. Las dos rutas nativas rechazan una pasarela que no está en esa lista (`WC_Form_Handler::pay_action` y `CheckoutOrder`). Sin línea de ahorro nada cambia; si no hay pasarela prepago disponible, no se ofrece ninguna. `reconcileOrder` compara con el carrito solo en el pago desde el carrito (`/checkout`), nunca al pagar un pedido existente.

## Ficha de producto

Tema: `inc/store-payment-options.php`, `assets/js/payment-options.js`, `assets/css/product.css`. Se muestran «Pago anticipado» (precio y «Ahorras $ X») y «Pago contra entrega» (precio), «Envío incluido.» y el botón «Comprar por $ X» de la opción elegida (con JavaScript; sin él se leen ambos precios y el formulario nativo funciona). Si la tienda no tiene una pasarela habilitada de un tipo, esa opción no se muestra. La elección viaja en el formulario como `bakata_pay_pref`: solo preselecciona el medio en el pago, nunca fija un precio. No se mencionan tiempos de envío. «Envío incluido» es la palabra de la dueña: T3 debe configurar el envío para que sea cierto.

## Probarlo en local

1. `python scripts/dev_sandbox.py init|up|bootstrap control`. Ajustes del sandbox: `woocommerce_price_num_decimals` 0, separador de miles `.`, decimal `,`, `woocommerce_coming_soon` no.
2. Fixtures: `footer-fixtures-ci.php`, `checkout-fixtures-ci.php` (activa también contra entrega) y `product-fixtures-ci.php` (cuatro productos `ci-pay-*`), con `wp eval`.
3. Solo en el sandbox, un plugin de uso obligatorio desechable `wp-content/mu-plugins/bakata-qa-payments.php` con una pasarela falsa `woo-mercado-pago-fake` (y su integración de bloques) y, si la opción `bakata_qa_free_shipping` existe, envío en 0:

```php
<?php
// Disposable sandbox-only (never deploy): fake prepaid gateway, shipping included, and switches driven by cookies.
//   bakata_qa_hide=cod,bacs  removes those gateways from the available list (as a shipping restriction would)
//   bakata_qa_pending=1      leaves the order pending after "paying" (an unfinished payment)
// GET /wp-json/bakata-qa/v1/attempts counts the payments really attempted.
function bakata_qa_attempt() { update_option('bakata_qa_attempts', (int) get_option('bakata_qa_attempts', 0) + 1); }
add_filter('woocommerce_payment_gateways', function ($g) {
    $g[] = 'Bakata_QA_Fake_Prepaid';
    return $g;
});
add_action('plugins_loaded', function () {
    if (!class_exists('WC_Payment_Gateway')) return;
    class Bakata_QA_Fake_Prepaid extends WC_Payment_Gateway {
        public function __construct() {
            $this->id = 'woo-mercado-pago-fake';
            $this->method_title = 'Fake prepaid';
            $this->title = 'Mercado Pago de prueba';
            $this->description = 'Disposable QA gateway.';
            $this->has_fields = false;
            $this->enabled = 'yes';
            $this->supports = ['products'];
        }
        public function is_available() { return true; }
        public function process_payment($order_id) {
            bakata_qa_attempt();
            $order = wc_get_order($order_id);
            $order->update_status(!empty($_COOKIE['bakata_qa_pending']) ? 'pending' : 'on-hold', 'QA fake prepaid');
            if (WC()->cart) WC()->cart->empty_cart();
            return ['result' => 'success', 'redirect' => $this->get_return_url($order)];
        }
    }
}, 20);
add_filter('woocommerce_cod_process_payment_order_status', function ($status) {
    bakata_qa_attempt();
    return !empty($_COOKIE['bakata_qa_pending']) ? 'pending' : $status;
});
add_filter('woocommerce_available_payment_gateways', function ($gateways) {
    foreach (array_filter(explode(',', (string) ($_COOKIE['bakata_qa_hide'] ?? ''))) as $id) {
        unset($gateways[sanitize_key($id)]);
    }
    return $gateways;
}, 5);
add_filter('woocommerce_package_rates', function ($rates) {
    if (!get_option('bakata_qa_free_shipping')) return $rates;
    foreach ($rates as $r) { $r->set_cost(0); $r->set_taxes([]); }
    return $rates;
});
add_action('rest_api_init', function () {
    register_rest_route('bakata-qa/v1', '/attempts', ['methods' => 'GET', 'permission_callback' => '__return_true',
        'callback' => fn() => ['attempts' => (int) get_option('bakata_qa_attempts', 0)]]);
});
add_action('rest_api_init', function () {
    // Stored order as the database holds it, for the QA suite only.
    register_rest_route('bakata-qa/v1', '/order/(?P<id>\\d+)', ['methods' => 'GET', 'permission_callback' => '__return_true',
        'callback' => function ($request) {
            $order = wc_get_order((int) $request['id']);
            if (!$order || !hash_equals($order->get_order_key(), (string) $request['key'])) return new WP_Error('qa_no_order', 'No order', ['status' => 404]);
            $fees = [];
            foreach ($order->get_items('fee') as $item) $fees[] = ['name' => $item->get_name(), 'total' => (int) round((float) $item->get_total())];
            return ['status' => $order->get_status(), 'payment_method' => $order->get_payment_method(), 'total' => (int) round((float) $order->get_total()), 'fees' => $fees];
        }]);
});
add_action('woocommerce_blocks_payment_method_type_registration', function ($registry) {
    if (!class_exists('Automattic\\WooCommerce\\Blocks\\Payments\\Integrations\\AbstractPaymentMethodType')) return;
    $registry->register(new class extends Automattic\WooCommerce\Blocks\Payments\Integrations\AbstractPaymentMethodType {
        protected $name = 'woo-mercado-pago-fake';
        public function initialize() {}
        public function is_active() { return true; }
        public function get_payment_method_script_handles() {
            wp_register_script('bakata-qa-fake-prepaid', '', ['wc-blocks-registry', 'wp-element'], '1', true);
            wp_add_inline_script('bakata-qa-fake-prepaid', "(function(){var r=window.wc.wcBlocksRegistry,e=window.wp.element.createElement;r.registerPaymentMethod({name:'woo-mercado-pago-fake',label:e('span',null,'Mercado Pago de prueba'),content:e('span',null,'Prueba'),edit:e('span',null,'Prueba'),canMakePayment:function(){return true},ariaLabel:'Mercado Pago de prueba',supports:{features:['products']}});})();");
            return ['bakata-qa-fake-prepaid'];
        }
        public function get_payment_method_data() { return []; }
    });
});
```

   El mismo plugin lee cookies solo en el sandbox: `bakata_qa_hide=cod,bacs` oculta pasarelas del listado disponible, `bakata_qa_pending=1` deja el pedido pendiente tras «pagar», y expone `/wp-json/bakata-qa/v1/order/<id>?key=` (pedido guardado: medio, total, líneas) y `/attempts` (pagos realmente intentados).
4. `BAKATA_CI_FIXTURES=1 BAKATA_QA_BASE_URL=http://localhost:<puerto>/ node qa/prepaid-price.mjs` (con `bakata_qa_free_shipping` en 1; `BAKATA_QA_ONLY=pages|purchases|missing|existing` corre un grupo). Cada compra comprueba también el pedido guardado. Antes de correr `qa/checkout.mjs`, borrar esa opción: espera 12.000 de envío.
5. `python scripts/dev_sandbox.py down control --volumes`.

## Para CI (no editado aquí)

`.github/workflows/ci.yml` necesitaría, junto a la línea de `test-pricing-preview.php` (líneas 144 y 1137), la misma línea con `/src/scripts/test-prepaid-price.php`; y en el trabajo de navegador, tras `product-fixtures-ci.php`, el mu-plugin de arriba y `node qa/prepaid-price.mjs`.

## Límites

No probado: checkout clásico (shortcode; sí la página clásica de pagar un pedido existente), pasarela real de Mercado Pago, variaciones (el precio de pago anticipado es solo de productos simples), correos reales.
