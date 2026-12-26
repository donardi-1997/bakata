/* Prepaid price field: live hint only. The server validates and decides. */
(function () {
  'use strict';
  var field = document.getElementById('_bakata_prepaid_price');
  if (!field) return;
  var regular = document.getElementById('_regular_price');
  var sale = document.getElementById('_sale_price');
  var hint = document.createElement('p');
  hint.className = 'description';
  hint.setAttribute('role', 'status');
  field.insertAdjacentElement('afterend', hint);

  function whole(text) {
    var t = String(text || '').replace(/^\s*\$\s*/, '').trim();
    if (/^\d+$/.test(t)) return parseInt(t, 10);
    if (/^\d{1,3}(\.\d{3})+$/.test(t)) return parseInt(t.replace(/\./g, ''), 10);
    return null;
  }
  function pesos(n) { return '$ ' + n.toLocaleString('es-CO'); }
  function update() {
    var raw = field.value.trim();
    hint.textContent = '';
    if (!raw) return;
    var price = whole(raw);
    if (price === null) { hint.textContent = 'Escribe un número entero de pesos, sin decimales.'; return; }
    var saleValue = sale && sale.value ? parseFloat(sale.value) : 0;
    var active = saleValue > 0 ? saleValue : (regular && regular.value ? parseFloat(regular.value) : 0);
    if (price <= 0 || (active > 0 && price >= active)) { hint.textContent = 'Debe ser mayor que cero y menor que el precio actual.'; return; }
    if (active > 0) hint.textContent = 'Quien pague por anticipado ahorra ' + pesos(Math.round(active - price)) + ' por unidad.';
  }
  [field, regular, sale].forEach(function (el) { if (el) el.addEventListener('input', update); });
  update();
})();
