/* Bakatá prelaunch: show imported Dropi images in wp-admin through the authenticated handler.
 * Only the <img> on screen changes. Links, fields, attachment data and editor content keep the
 * upload address, so nothing private can be saved. */
(function () {
  'use strict';
  var NAME = /^dropi-[1-9][0-9]{0,11}-[a-f0-9]{24}(?:-scaled|-[1-9][0-9]{0,3}x[1-9][0-9]{0,3})?\.jpg$/;
  var EDITABLE = '[contenteditable="true"], .editor-styles-wrapper, .block-editor-block-list__layout';

  function privateUrl(src, config, base) {
    var url, uploads;
    try { url = new URL(src, base); uploads = new URL(config.uploads, base); } catch (e) { return ''; }
    if (url.host !== uploads.host || url.pathname.indexOf(uploads.pathname) !== 0) { return ''; }
    var name = url.pathname.slice(uploads.pathname.length);
    return NAME.test(name) ? config.handler + '?bakata_private_media=' + name : '';
  }

  function show(img, config, base) {
    var next = privateUrl(img.getAttribute('src') || '', config, base);
    if (!next || img.closest(EDITABLE)) { return false; }
    img.removeAttribute('srcset');
    img.removeAttribute('sizes');
    img.setAttribute('src', next);
    return true;
  }

  if (typeof module === 'object' && module.exports) { module.exports = { privateUrl: privateUrl, show: show }; return; }

  var config = window.bakataPrivateDropiMedia;
  if (!config || !config.uploads || !config.handler) { return; }
  function scan(node) {
    if (node.nodeType !== 1) { return; }
    if (node.tagName === 'IMG') { show(node, config, location.href); return; }
    Array.prototype.forEach.call(node.querySelectorAll('img[src*="/bakata-dropi/"]'), function (img) { show(img, config, location.href); });
  }
  scan(document.body);
  new MutationObserver(function (changes) {
    changes.forEach(function (change) {
      if (change.type === 'attributes') { scan(change.target); } else { Array.prototype.forEach.call(change.addedNodes, scan); }
    });
  }).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['src'] });
}());
