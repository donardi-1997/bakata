/* Prepaid price field: live hint only. The server validates and decides. */
(function () {
  'use strict';
  var field = document.getElementById('_bakata_prepaid_price');
  if (!field) return;
  var regular = document.getElementById('_regular_price');
  var sale = document.getElementById('_sale_price');
  var saleFrom = document.getElementById('_sale_price_dates_from');
  var saleTo = document.getElementById('_sale_price_dates_to');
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
  // Whole days from today to a date field (YYYY-MM-DD), or null when empty.
  function daysFromToday(input) {
    var m = input && /^(\d{4})-(\d{2})-(\d{2})$/.exec(input.value.trim());
    if (!m) return null;
    var now = new Date();
    var today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
    return Math.round((Date.UTC(+m[1], +m[2] - 1, +m[3]) - today) / 86400000);
  }
  // The server counts a sale only while it is scheduled now. 'yes', 'no', or null when the dates are within a day of
  // today (site time zone may differ from this browser): then the hint stays silent.
  function saleIsActive() {
    var from = daysFromToday(saleFrom), to = daysFromToday(saleTo);
    if ((from !== null && from >= 2) || (to !== null && to <= -2)) return 'no';
    if ((from === null || from <= -1) && (to === null || to >= 1)) return 'yes';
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
    var scheduled = saleValue > 0 ? saleIsActive() : 'no';
    if (scheduled === null) return; // cannot tell which price is active today: leave it to the server
    var active = scheduled === 'yes' ? saleValue : (regular && regular.value ? parseFloat(regular.value) : 0);
    if (price <= 0 || (active > 0 && price >= active)) { hint.textContent = 'Debe ser mayor que cero y menor que el precio actual.'; return; }
    if (active > 0) hint.textContent = 'Quien pague por anticipado ahorra ' + pesos(Math.round(active - price)) + ' por unidad.';
  }
  [field, regular, sale, saleFrom, saleTo].forEach(function (el) { if (el) el.addEventListener('input', update); });
  update();
})();
