/*
 * Runs inside the hidden sandboxed iframe at /?bakata_meta_frame=1 (opaque origin, no referrer). It is the only place
 * fbevents runs for InitiateCheckout and Purchase, so Meta sees this clean address and never the cart, checkout or
 * order page. It does nothing until its parent hands it validated plain data.
 */
(function () {
  'use strict';
  var parent = window.parent;
  if (!parent || parent === window) return;
  var PIXEL = /^[A-Za-z0-9_-]{1,80}$/;
  var EVENT_ID = /^[a-f0-9]{32}$/;
  var FBP = /^fb\.[0-9]\.[0-9]{10,13}\.[0-9]{5,20}$/;
  var FBC = /^fb\.[0-9]\.[0-9]{10,13}\.[A-Za-z0-9_.-]{4,300}$/;
  var started = false;

  // An opaque origin has no cookie store: document.cookie throws. fbevents reads and writes _fbp/_fbc through it, so
  // give it an in-memory jar holding only the two validated identifiers the page already had. Nothing is persisted.
  function jar(ids) {
    var store = {};
    if (ids && typeof ids._fbp === 'string' && FBP.test(ids._fbp)) store._fbp = ids._fbp;
    if (ids && typeof ids._fbc === 'string' && FBC.test(ids._fbc)) store._fbc = ids._fbc;
    try {
      Object.defineProperty(document, 'cookie', {
        configurable: true,
        get: function () { return Object.keys(store).map(function (k) { return k + '=' + store[k]; }).join('; '); },
        set: function (line) {
          var parts = String(line).split(';');
          var eq = parts[0].indexOf('=');
          if (eq < 1) return;
          var name = parts[0].slice(0, eq).trim(), value = parts[0].slice(eq + 1).trim();
          var expired = parts.some(function (p) { return /^\s*max-age\s*=\s*(0|-)/i.test(p) || (/^\s*expires\s*=/i.test(p) && Date.parse(p.split('=')[1]) < Date.now()); });
          if (expired) delete store[name]; else store[name] = value;
        }
      });
    } catch (e) { /* no jar: events still go, without the identifiers */ }
  }

  function params(p) {
    if (!p || p.content_type !== 'product' || p.currency !== 'COP') return null;
    if (!Array.isArray(p.content_ids) || !p.content_ids.length || p.content_ids.length > 100) return null;
    if (!p.content_ids.every(function (id) { return typeof id === 'string' && /^[0-9]{1,12}$/.test(id); })) return null;
    if (typeof p.value !== 'number' || !isFinite(p.value) || p.value < 0 || p.value > 1e12) return null;
    if (!Number.isInteger(p.num_items) || p.num_items < 1 || p.num_items > 1e6) return null;
    return { content_ids: p.content_ids, content_type: 'product', value: p.value, currency: 'COP', num_items: p.num_items };
  }

  function load() {
    !function (f, b, e, v, n, t, s) {
      if (f.fbq) return;
      n = f.fbq = function () { n.callMethod ? n.callMethod.apply(n, arguments) : n.queue.push(arguments); };
      if (!f._fbq) f._fbq = n;
      n.push = n; n.loaded = !0; n.version = '2.0'; n.queue = [];
      t = b.createElement(e); t.async = !0; t.src = v;
      s = b.getElementsByTagName(e)[0]; s.parentNode.insertBefore(t, s);
    }(window, document, 'script', 'https://connect.facebook.net/en_US/fbevents.js');
  }

  window.addEventListener('message', function (e) {
    if (e.source !== parent || started) return;
    var m = e.data;
    if (!m || m.bakata !== 'meta-events' || typeof m.pixel !== 'string' || !PIXEL.test(m.pixel) || !Array.isArray(m.events)) return;
    var list = [];
    m.events.slice(0, 2).forEach(function (ev) {
      var p = ev && (ev.name === 'InitiateCheckout' || ev.name === 'Purchase') ? params(ev.params) : null;
      if (p && typeof ev.eventID === 'string' && EVENT_ID.test(ev.eventID)) list.push({ name: ev.name, params: p, eventID: ev.eventID });
    });
    if (!list.length) return;
    started = true;
    jar(m.ids);
    load();
    fbq('set', 'autoConfig', false, m.pixel);
    fbq('init', m.pixel);
    list.forEach(function (ev) { fbq('track', ev.name, ev.params, { eventID: ev.eventID }); });
  });

  parent.postMessage({ bakata: 'meta-frame-ready' }, '*');
})();
