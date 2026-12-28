/* Product page: the Comprar button names the price of the chosen payment option.
 * Progressive enhancement: without this script both prices are readable and the native form works.
 * The text is information; the server decides the amount charged from the method really used. */
(function () {
  'use strict';
  document.querySelectorAll('[data-bk-pay]').forEach(function (box) {
    var form = box.closest('form');
    var button = form && form.querySelector('.bk-buy-now');
    if (!button) return;
    function chosen() {
      return box.querySelector('input[type="radio"]:checked') || box.querySelector('input[type="hidden"][data-bk-label]');
    }
    function sync() {
      var input = chosen();
      if (input) button.textContent = 'Comprar por ' + input.getAttribute('data-bk-label');
    }
    box.addEventListener('change', sync);
    sync();
  });
})();

/* Enter in quantity clicks the form's hidden first submitter, which WooCommerce does not watch.
 * Click "Agregar al carrito" instead: same POST, behind WooCommerce's own variation guard.
 * Without JavaScript the hidden button submits and the server validates. */
(function () {
  'use strict';
  document.querySelectorAll('[data-bk-enter]').forEach(function (enter) {
    enter.addEventListener('click', function (event) {
      var add = enter.form.querySelector('.single_add_to_cart_button:not(.bk-buy-now)');
      if (!add) return;
      event.preventDefault();
      add.click();
    });
  });
})();
