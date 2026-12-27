/*
 * Runs inside the hidden sandboxed iframe at /?bakata_meta_frame=1 (opaque origin, no referrer). It is the only place
 * fbevents runs, for every Meta event (PageView, ViewContent, AddToCart, InitiateCheckout, Purchase), so Meta sees this
 * clean address and never a storefront address, referrer or fragment. It does nothing until its parent hands it
 * explicitly shaped data, and it takes only the fields each event is defined to have.
 */
(function () {
  'use strict';
  var parent = window.parent;
  if (!parent || parent === window) return;
  // Defence in depth where the browser says who embeds us (Chromium, Safari; absent in Firefox): only this site.
  var ancestors = window.location.ancestorOrigins;
  for (var a = 0; ancestors && a < ancestors.length; a++) if (ancestors[a] !== window.location.origin) return;
  var PIXEL = /^[A-Za-z0-9_-]{1,80}$/;
  var EVENT_ID = /^[a-f0-9]{32}$/;
  var FBP = /^fb\.[0-9]\.[0-9]{10,13}\.[0-9]{5,20}$/;
  var FBC = /^fb\.[0-9]\.[0-9]{10,13}\.[A-Za-z0-9_.-]{4,300}$/;
  var pixel = '', loaded = false, waiting = [];
  var SHAPE = { PageView: 0, ViewContent: 1, AddToCart: 1, InitiateCheckout: 2, Purchase: 2 }; // 0 none, 1 content, 2 content + count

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

  function content(p, count) {
    if (!p || p.content_type !== 'product' || p.currency !== 'COP') return null;
    if (!Array.isArray(p.content_ids) || !p.content_ids.length || p.content_ids.length > 100) return null;
    if (!p.content_ids.every(function (id) { return typeof id === 'string' && /^[0-9]{1,12}$/.test(id); })) return null;
    if (typeof p.value !== 'number' || !isFinite(p.value) || p.value < 0 || p.value > 1e12) return null;
    var out = { content_ids: p.content_ids.slice(), content_type: 'product', value: p.value, currency: 'COP' };
    if (count) {
      if (!Number.isInteger(p.num_items) || p.num_items < 1 || p.num_items > 1e6) return null;
      out.num_items = p.num_items;
    }
    return out;
  }

  // One explicit shape per event; anything else (extra fields, odd types) is dropped.
  function shape(ev) {
    if (!ev || typeof ev.name !== 'string' || !Object.prototype.hasOwnProperty.call(SHAPE, ev.name)) return null;
    var kind = SHAPE[ev.name], id = ev.eventID;
    if (id !== undefined && !(typeof id === 'string' && EVENT_ID.test(id))) return null;
    if (kind === 2 && id === undefined) return null;
    var out = { name: ev.name, eventID: id };
    if (kind) { out.params = content(ev.params, kind === 2); if (!out.params) return null; }
    return out;
  }

  function confirm(ids) { if (ids.length) parent.postMessage({ bakata: 'meta-sent', ids: ids }, '*'); }

  function load(done) {
    !function (f, b, e, v, n, t, s) {
      if (f.fbq) return;
      n = f.fbq = function () { n.callMethod ? n.callMethod.apply(n, arguments) : n.queue.push(arguments); };
      if (!f._fbq) f._fbq = n;
      n.push = n; n.loaded = !0; n.version = '2.0'; n.queue = [];
      t = b.createElement(e); t.async = !0; t.src = v; t.onload = done;
      s = b.getElementsByTagName(e)[0]; s.parentNode.insertBefore(t, s);
    }(window, document, 'script', 'https://connect.facebook.net/en_US/fbevents.js');
  }

  window.addEventListener('message', function (e) {
    if (e.source !== parent) return;
    var m = e.data;
    if (!m || m.bakata !== 'meta-events' || typeof m.pixel !== 'string' || !PIXEL.test(m.pixel) || !Array.isArray(m.events)) return;
    if (pixel && m.pixel !== pixel) return;
    var list = [];
    m.events.slice(0, 5).forEach(function (ev) { var s = shape(ev); if (s) list.push(s); });
    if (!list.length) return;
    if (!pixel) {
      pixel = m.pixel;
      jar(m.ids);
      // "Sent" means fbevents itself loaded and took the queued events: not that the network request succeeded.
      load(function () { loaded = true; confirm(waiting); waiting = []; });
      fbq('set', 'autoConfig', false, pixel);
      fbq('init', pixel);
    }
    var ids = [];
    list.forEach(function (ev) {
      if (ev.params && ev.eventID) fbq('track', ev.name, ev.params, { eventID: ev.eventID });
      else if (ev.params) fbq('track', ev.name, ev.params);
      else fbq('track', ev.name);
      if (ev.eventID) ids.push(ev.eventID);
    });
    if (loaded) confirm(ids); else waiting = waiting.concat(ids);
  });

  parent.postMessage({ bakata: 'meta-frame-ready' }, '*');
})();
