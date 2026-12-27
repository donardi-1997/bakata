/*
 * AddToCart for the Meta Pixel on open pages (shop, product). Reads the Store API answer (blocks), the classic
 * added_to_cart event, or the product form that posts and comes back to the same page with the success notice; sends
 * only product id, value and currency, through the bridge to the isolated frame. Never runs on cart, checkout or order pages.
 */
(function () {
  'use strict';
  if (window.__bakataMetaAtc) return;
  window.__bakataMetaAtc = true;
  var prices = (window.bakataMetaPixel && window.bakataMetaPixel.prices) || {};
  var last = { id: '', at: 0 };

  function track(id, value) {
    id = String(id);
    if (!/^[0-9]{1,12}$/.test(id) || !window.bakataMetaBridge || !(value >= 0)) return;
    var now = Date.now();
    if (last.id === id && now - last.at < 1500) return;
    last = { id: id, at: now };
    window.bakataMetaBridge.send({ name: 'AddToCart', params: { content_ids: [id], content_type: 'product', value: Math.round(value), currency: 'COP' } });
  }

  function fromCart(cart, id, qty) {
    var items = cart && Array.isArray(cart.items) ? cart.items : [];
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      if (it && (it.id === id || it.parent === id) && it.prices && it.prices.price !== undefined) {
        var unit = Number(it.prices.price) / Math.pow(10, Number(it.prices.currency_minor_unit || 0));
        return { id: it.parent || it.id, value: unit * qty };
      }
    }
    return null;
  }

  function added(body, cart) {
    if (!body || !cart) return;
    var id = Number(body.id), qty = Number(body.quantity) || 1;
    var hit = id > 0 ? fromCart(cart, id, qty) : null;
    if (hit) track(hit.id, hit.value);
  }

  function parse(text) { try { return JSON.parse(text); } catch (e) { return null; } }

  if (typeof window.fetch === 'function') {
    var original = window.fetch;
    window.fetch = function (input, init) {
      var result = original.apply(this, arguments);
      try {
        var url = String(typeof input === 'string' ? input : (input && input.url) || '');
        var method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
        var bodyText = init && typeof init.body === 'string' ? init.body : '';
        var single = /\/wc\/store\/v1\/cart\/add-item/.test(url);
        var batch = /\/wc\/store\/v1\/batch/.test(url);
        if (method === 'POST' && (single || batch) && bodyText) {
          var sent = parse(bodyText);
          result.then(function (response) {
            if (!response || !response.ok) return;
            return response.clone().json().then(function (json) {
              if (single) { added(sent, json); return; }
              var requests = sent && Array.isArray(sent.requests) ? sent.requests : [];
              var responses = json && Array.isArray(json.responses) ? json.responses : [];
              requests.forEach(function (rq, i) {
                if (rq && /\/cart\/add-item/.test(String(rq.path || '')) && responses[i] && responses[i].status === 200) added(rq.data || rq.body, responses[i].body);
              });
            });
          }).catch(function () {});
        }
      } catch (e) { /* tracking never breaks the cart */ }
      return result;
    };
  }

  // The product form posts and redirects back to the product page: remember the click, confirm with the success notice.
  var PENDING = 'bakata_meta_atc';
  try {
    var pending = parse(sessionStorage.getItem(PENDING) || 'null');
    sessionStorage.removeItem(PENDING);
    if (pending && Date.now() - pending.at < 60000 && prices[pending.id] !== undefined
        && document.querySelector('.woocommerce-notices-wrapper .woocommerce-message, .wc-block-components-notice-banner.is-success')) {
      // Content id stays the parent product (as ViewContent and Purchase); the value is the selected variation's price.
      track(pending.id, (typeof pending.unit === 'number' ? pending.unit : prices[pending.id]) * pending.qty);
    }
  } catch (e) { /* ignore */ }
  // Variable product: the price of the variation selected in the form. WooCommerce announces it with the jQuery
  // found_variation event (embedded or AJAX variations alike) and clears it on reset; the variations printed in the
  // form are only a fallback. Unknown price: null, and then no AddToCart rather than a wrong value.
  function bindVariations() {
    if (!window.jQuery || window.__bakataMetaVar) return;
    window.__bakataMetaVar = true;
    window.jQuery(document).on('found_variation', 'form.variations_form', function (event, variation) {
      this.__bakataVariation = variation && Number(variation.display_price) >= 0 ? { id: Number(variation.variation_id), price: Number(variation.display_price) } : null;
    }).on('reset_data hide_variation', 'form.variations_form', function () { this.__bakataVariation = null; });
  }
  bindVariations();
  window.addEventListener('load', bindVariations);
  function variationPrice(form) {
    var chosen = form.querySelector('input[name="variation_id"]');
    if (!chosen) return undefined; // not a variable product
    var vid = Number(chosen.value);
    if (!(vid > 0)) return null;
    var seen = form.__bakataVariation;
    if (seen && seen.id === vid) return seen.price;
    var list = parse(form.getAttribute('data-product_variations') || 'null');
    for (var i = 0; Array.isArray(list) && i < list.length; i++) if (list[i] && Number(list[i].variation_id) === vid && Number(list[i].display_price) >= 0) return Number(list[i].display_price);
    return null;
  }
  document.addEventListener('submit', function (event) {
    try {
      var form = event.target;
      if (!form || !form.classList || !form.classList.contains('cart')) return;
      var field = event.submitter && event.submitter.name === 'add-to-cart' ? event.submitter : form.querySelector('[name="add-to-cart"]');
      var qty = form.querySelector('input[name="quantity"]');
      var id = field ? String(field.value) : '';
      var unit = variationPrice(form);
      if (unit === null) return; // a variation is chosen but its price is unknown
      if (/^[0-9]{1,12}$/.test(id)) sessionStorage.setItem(PENDING, JSON.stringify({ id: id, qty: Math.max(1, Number(qty && qty.value) || 1), unit: unit === undefined ? null : unit, at: Date.now() }));
    } catch (e) { /* ignore */ }
  }, true);

  if (window.jQuery) {
    window.jQuery(document.body).on('added_to_cart', function (event, fragments, hash, button) {
      try {
        var el = button && button[0] ? button[0] : null;
        var id = el ? el.getAttribute('data-product_id') : '';
        var qty = el ? Number(el.getAttribute('data-quantity')) || 1 : 1;
        if (id && prices[id] !== undefined) track(id, prices[id] * qty);
      } catch (e) { /* ignore */ }
    });
  }
})();
