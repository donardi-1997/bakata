/* Product page: the button names the price of the chosen payment option.
 * Progressive enhancement: without this script both prices are readable and the native form works.
 * The text is information; the server decides the amount charged from the method really used. */
(function () {
  'use strict';
  document.querySelectorAll('[data-bk-pay]').forEach(function (box) {
    var form = box.closest('form');
    var button = form && form.querySelector('.single_add_to_cart_button');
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
