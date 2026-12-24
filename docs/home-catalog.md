# Homepage · categorías y productos destacados

Los shortcodes bakata_categories y bakata_featured_products se renderizan desde front-page.html y usan el Design System. No crean ni modifican datos. Categorías principales con productos (conteo de términos de WooCommerce), máximo seis, orden alfabético, sin categoría predeterminada. Si existe miniatura real se usa; en caso contrario se muestra un icono neutro. El enlace de sección apunta a la tienda, no a una página de categorías inexistente. El catálogo vacío muestra estados explícitos, no tarjetas inventadas.

Productos: hasta cuatro destacados publicados, visibles en catálogo, sin contraseña requerida; consulta acotada de 12 candidatos mediante wc_get_products, orden por fecha descendente. Respeta la configuración de ocultar agotados y los filtros de visibilidad WooCommerce. No rellena con productos no destacados. Precio, moneda, imágenes, valoración y cantidad de valoraciones provienen de WooCommerce; sin valoración real se omite. Las imágenes faltantes utilizan el placeholder de WooCommerce. Productos simples comprables con stock usan un formulario POST estándar de WooCommerce hacia el carrito; WooCommerce aplica validaciones de compra. Los variables, agrupados, externos y no comprables enlazan a la ficha. No incluye lista de deseos ni AJAX. No se muestran afirmaciones de envíos o devoluciones todavía.

Para poblar el catálogo, crear categorías reales en Productos > Categorías, asignar productos autorizados y marcar como destacados en WooCommerce. Los estados vacíos permanecen hasta que existan datos. CI usa una base desechable local para comprobar que categorías, destacados visibles, precios, acciones y exclusión de productos ocultos/borradores funcionan. No ejecutar fixtures en desarrollo remoto ni producción. Pendiente: prueba de compra en sandbox, navegación real, responsive, accesibilidad y catálogo completo.

## Home «con vida» (carruseles)

- Categorías, destacados y recién llegados usan pistas `scroll-snap` (`.bk-carousel__track`) con flechas que añade `assets/js/home-strips.js` solo cuando hay desbordamiento. Sin JavaScript siguen siendo listas desplazables.
- Los productos del home toman hasta 8 elementos (antes 4); las secciones siguen siendo datos reales de WooCommerce: nada de productos, precios ni categorías inventados. La descripción bajo cada categoría sale de la descripción del término, si existe.
- Revelado al hacer scroll: solo se activa con JavaScript, fuera de la vista inicial y sin `prefers-reduced-motion`.
- WordPress (`wpautop`) inyecta `<br>` y `<p>` vacíos dentro del HTML de los shortcodes; `catalog.css` los oculta en las tarjetas.
