/*
 * Page-side half of the Meta Pixel hand-off. fbevents never runs in this page: the events the server printed (and the
 * AddToCart ones meta-pixel.js reports through window.bakataMetaBridge) go, as explicitly shaped data, to the hidden
 * sandboxed frame with the clean address. Nothing about this page (address, referrer, query, fragment, order, contact)
 * is in the messages.
 */
(function () {
  'use strict';
  var node = document.getElementById('bakata-meta-events');
  if (!node) return;
  var data;
  try { data = JSON.parse(node.textContent || ''); } catch (e) { return; }
  if (!data || typeof data.pixel !== 'string' || !Array.isArray(data.events)) return;
  var STORE = 'bakata_meta_sent';
  // Meta's own browser and click identifiers, only if they already exist as first-party cookies.
  var FBP = /^fb\.[0-9]\.[0-9]{10,13}\.[0-9]{5,20}$/;
  var FBC = /^fb\.[0-9]\.[0-9]{10,13}\.[A-Za-z0-9_.-]{4,300}$/;
  var ready = false;
  var queue = data.events.slice();

  // Browser-only "seen" marker per eventID (conversions). It is written when the frame says fbevents loaded and took
  // the event, never before; it is not proof that Meta received it, and it does not cross browsers.
  function seen() {
    try { return (localStorage.getItem(STORE) || '').split(',').filter(Boolean); } catch (e) { return []; }
  }
  function remember(ids) {
    try { localStorage.setItem(STORE, seen().concat(ids).slice(-50).join(',')); } catch (e) { /* storage blocked */ }
  }
  function cookie(name, pattern) {
    var m = document.cookie.match(new RegExp('(?:^|; )' + name + '=([^;]*)'));
    var value = '';
    try { value = m ? decodeURIComponent(m[1]) : ''; } catch (e) { /* malformed escape: no attribution, the event still goes */ }
    return pattern.test(value) ? value : '';
  }
  function pick(source, keys) {
    var out = {};
    keys.forEach(function (k) { if (source && source[k] !== undefined) out[k] = source[k]; });
    return out;
  }
  // Only the fields each event is defined to have leave this page.
  function shaped(ev) {
    if (!ev || typeof ev.name !== 'string') return null;
    var out = { name: ev.name };
    if (ev.params) out.params = pick(ev.params, ['content_ids', 'content_type', 'value', 'currency', 'num_items']);
    if (typeof ev.eventID === 'string') out.eventID = ev.eventID;
    return out;
  }

  function flush() {
    var frame = document.getElementById('bakata-meta-frame');
    if (!ready || !frame || !frame.contentWindow || !queue.length) return;
    var done = seen();
    var events = queue.splice(0).map(shaped).filter(function (ev) { return ev && !(ev.eventID && done.indexOf(ev.eventID) >= 0); });
    if (!events.length) return;
    var ids = {};
    var fbp = cookie('_fbp', FBP), fbc = cookie('_fbc', FBC);
    if (fbp) ids._fbp = fbp;
    if (fbc) ids._fbc = fbc;
    // The frame has an opaque origin, so "*" is the only target; the data is event shapes and Meta's own _fbp/_fbc.
    frame.contentWindow.postMessage({ bakata: 'meta-events', pixel: data.pixel, events: events, ids: ids }, '*');
  }

  window.bakataMetaBridge = { send: function (ev) { queue.push(ev); flush(); } };

  // This script runs before the iframe is parsed, so the frame is looked up when its message arrives.
  window.addEventListener('message', function (e) {
    var frame = document.getElementById('bakata-meta-frame');
    if (!frame || !frame.contentWindow || e.source !== frame.contentWindow || !e.data) return;
    if (e.data.bakata === 'meta-sent' && Array.isArray(e.data.ids)) {
      remember(e.data.ids.filter(function (id) { return typeof id === 'string' && /^[a-f0-9]{32}$/.test(id); }));
    } else if (e.data.bakata === 'meta-frame-ready' && !ready) {
      ready = true;
      flush();
    }
  });
})();
