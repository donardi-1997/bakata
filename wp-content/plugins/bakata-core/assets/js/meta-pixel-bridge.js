/*
 * Cart-side half of the Meta Pixel hand-off (checkout and order pages): when the hidden frame says it is ready, send it
 * the events the server printed, once per event ID in this browser. The pixel itself never runs in this page.
 */
(function () {
  'use strict';
  var node = document.getElementById('bakata-meta-events');
  if (!node) return;
  var data;
  try { data = JSON.parse(node.textContent || ''); } catch (e) { return; }
  if (!data || typeof data.pixel !== 'string' || !Array.isArray(data.events)) return;
  var STORE = 'bakata_meta_sent';
  // Meta's own browser and click identifiers, as the pixel wrote them on the open pages the visitor already saw.
  var FBP = /^fb\.[0-9]\.[0-9]{10,13}\.[0-9]{5,20}$/;
  var FBC = /^fb\.[0-9]\.[0-9]{10,13}\.[A-Za-z0-9_.-]{4,300}$/;
  var done = false;

  function seen() {
    try { return (localStorage.getItem(STORE) || '').split(',').filter(Boolean); } catch (e) { return []; }
  }
  function cookie(name, pattern) {
    var m = document.cookie.match(new RegExp('(?:^|; )' + name + '=([^;]*)'));
    var value = '';
    try { value = m ? decodeURIComponent(m[1]) : ''; } catch (e) { /* malformed escape: no attribution, the conversion still goes */ }
    return pattern.test(value) ? value : '';
  }
  function remember(ids) {
    try { localStorage.setItem(STORE, seen().concat(ids).slice(-50).join(',')); } catch (e) { /* storage blocked: the server marker still holds */ }
  }

  // This script runs before the iframe is parsed, so the frame is looked up when its message arrives.
  window.addEventListener('message', function (e) {
    var frame = document.getElementById('bakata-meta-frame');
    if (done || !frame || !frame.contentWindow || e.source !== frame.contentWindow) return;
    if (!e.data || e.data.bakata !== 'meta-frame-ready') return;
    done = true;
    var already = seen();
    var events = data.events.filter(function (ev) { return already.indexOf(ev.eventID) < 0; });
    if (!events.length) return;
    remember(events.map(function (ev) { return ev.eventID; }));
    // The frame has an opaque origin, so "*" is the only target; the data holds product ids, totals, an event id and Meta's own _fbp/_fbc.
    var ids = {};
    var fbp = cookie('_fbp', FBP), fbc = cookie('_fbc', FBC);
    if (fbp) ids._fbp = fbp;
    if (fbc) ids._fbc = fbc;
    frame.contentWindow.postMessage({ bakata: 'meta-events', pixel: data.pixel, events: events, ids: ids }, '*');
  });
})();
