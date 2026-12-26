# Dos precios según el medio de pago

Un producto simple puede tener dos precios: el de WooCommerce, que es el de **pago contra entrega**, y uno menor de **pago anticipado** (pasarela cuyo id empieza por `woo-mercado-pago-`). Quien decide cuánto se cobra es el servidor, según el medio de pago realmente usado; el navegador nunca envía un precio. Los pedidos de la dueña: «99.900 contra entrega», «el envío va incluido». Los 89.900 de pago anticipado son una propuesta que nadie objetó. Esto es la regla probada en local; no abre nada en producción (la configuración de pasarelas, envíos y la guardia es otra tarea: `odd/tasks/payment-prices.md`, T3).

## Regla

- Precio de pago anticipado: campo opcional junto al precio normal en el editor del producto (Bakatá Core, `src/Payments/PrepaidPriceAdmin.php`). Se guarda solo con permiso de edición del producto y nonce; debe ser un número entero de pesos, mayor que cero y menor que el precio activo (el de oferta si hay oferta). Si no cumple, se rechaza con un aviso en español y se conserva el valor anterior.
- Si el medio de pago es prepago, el carrito agrega una sola línea negativa, «Ahorro por pago anticipado»: (precio activo − precio de pago anticipado) × cantidad, por cada producto que lo tenga. Nunca es negativa ni se aplica dos veces. Con oferta cuyo precio no supera el de pago anticipado, no hay ahorro.
- Productos sin precio de pago anticipado se comportan como siempre.
- Los ids prepago están en un solo lugar: `PrepaidPrice::prefixes()`, filtrable con `bakata_prepaid_gateway_prefixes`.
- Todo el dinero se calcula en enteros de COP (`src/Payments/PrepaidPrice.php`, sin WordPress; prueba: `scripts/test-prepaid-price.php`).
- La línea se guarda en el pedido, así que reembolsos y correos la muestran. Antes de cobrar, `PrepaidPriceCart::reconcileOrder` (`woocommerce_store_api_checkout_order_processed`) la ajusta si no coincidiera con el medio del pedido.

## Cómo se entera el servidor del medio elegido (WooCommerce 11.3.1)

Interfaz nativa del Checkout block; no hace falta `extensionCartUpdate`:

- Al cambiar de medio, el bloque envía `POST /wc/store/v1/checkout?__experimental_calc_totals=true` con `{"payment_method": "<id>"}` (observado en el navegador). `src/StoreApi/Routes/V1/Checkout.php:417` (`get_route_update_response`) guarda `chosen_payment_method` en la sesión (`:504-509`) y recalcula totales (`:447`); el bloque redibuja con el carrito nuevo.
- Al confirmar, `process_order` (`Checkout.php:576`) calcula totales en `:608` **antes** de fijar el medio en el pedido (`Utilities/CheckoutTrait.php:373-377`). Por eso Core toma el medio de la propia petición (`rest_request_before_callbacks`) y, sin él, el de la sesión.
- Sin ninguna elección todavía (por ejemplo, Mercado Pago es el único medio activo), se usa el que WooCommerce preselecciona: `Utilities/PaymentUtils.php:92` (`get_default_payment_method`), así el primer total ya es correcto.
- Si el navegador mostraba un total más alto que el real, `validate_order_totals` (`Checkout.php:1207`, parámetro `expected_total`) rechaza con 409; si es menor, se cobra lo que calcula el servidor.

## Ficha de producto

Tema: `inc/store-payment-options.php`, `assets/js/payment-options.js`, `assets/css/product.css`. Se muestran «Pago anticipado» (precio y «Ahorras $ X») y «Pago contra entrega» (precio), «Envío incluido.» y el botón «Comprar por $ X» de la opción elegida (con JavaScript; sin él se leen ambos precios y el formulario nativo funciona). Si la tienda no tiene una pasarela habilitada de un tipo, esa opción no se muestra. La elección viaja en el formulario como `bakata_pay_pref`: solo preselecciona el medio en el pago, nunca fija un precio. No se mencionan tiempos de envío. «Envío incluido» es la palabra de la dueña: T3 debe configurar el envío para que sea cierto.

## Probarlo en local

1. `python scripts/dev_sandbox.py init|up|bootstrap control`. Ajustes del sandbox: `woocommerce_price_num_decimals` 0, separador de miles `.`, decimal `,`, `woocommerce_coming_soon` no.
2. Fixtures: `footer-fixtures-ci.php`, `checkout-fixtures-ci.php` (activa también contra entrega) y `product-fixtures-ci.php` (cuatro productos `ci-pay-*`), con `wp eval`.
3. Solo en el sandbox, un plugin de uso obligatorio desechable `wp-content/mu-plugins/bakata-qa-payments.php` con una pasarela falsa `woo-mercado-pago-fake` (y su integración de bloques) y, si la opción `bakata_qa_free_shipping` existe, envío en 0:

```php
<?php
// Disposable sandbox-only: fake prepaid gateway and shipping included (T3 will configure the real thing).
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
            $order = wc_get_order($order_id);
            $order->update_status('on-hold', 'QA fake prepaid');
            wc_reduce_stock_levels($order_id);
            WC()->cart->empty_cart();
            return ['result' => 'success', 'redirect' => $this->get_return_url($order)];
        }
    }
}, 20);
add_filter('woocommerce_package_rates', function ($rates) {
    if (!get_option('bakata_qa_free_shipping')) return $rates;
    foreach ($rates as $r) { $r->set_cost(0); $r->set_taxes([]); }
    return $rates;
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

4. `BAKATA_CI_FIXTURES=1 BAKATA_QA_BASE_URL=http://localhost:<puerto>/ node qa/prepaid-price.mjs` (con `bakata_qa_free_shipping` en 1). Antes de correr `qa/checkout.mjs`, borrar esa opción: espera 12.000 de envío.
5. `python scripts/dev_sandbox.py down control --volumes`.

## Para CI (no editado aquí)

`.github/workflows/ci.yml` necesitaría, junto a la línea de `test-pricing-preview.php` (líneas 144 y 1137), la misma línea con `/src/scripts/test-prepaid-price.php`; y en el trabajo de navegador, tras `product-fixtures-ci.php`, el mu-plugin de arriba y `node qa/prepaid-price.mjs`.

## Límites

No probado: checkout clásico (shortcode), pasarela real de Mercado Pago, variaciones (el precio de pago anticipado es solo de productos simples), correos reales.
