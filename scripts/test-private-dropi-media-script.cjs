// Offline checks for bakata-core/assets/js/private-dropi-media.js.
const assert = require('node:assert/strict');
const { privateUrl, show } = require('../wp-content/plugins/bakata-core/assets/js/private-dropi-media.js');
const config = { uploads: 'https://bakata.store/wp-content/uploads/bakata-dropi/', handler: 'https://bakata.store/wp-admin/index.php' };
const base = 'https://bakata.store/wp-admin/edit.php', h = 'a'.repeat(24), file = `dropi-41-${h}`;
const at = name => privateUrl(config.uploads + name, config, base);
for (const name of [`${file}.jpg`, `${file}-150x150.jpg`, `${file}-scaled.jpg`]) assert.equal(at(name), `${config.handler}?bakata_private_media=${name}`);
assert.equal(privateUrl(`/wp-content/uploads/bakata-dropi/${file}.jpg?x=1`, config, base), `${config.handler}?bakata_private_media=${file}.jpg`);
for (const src of ['', 'data:image/gif;base64,AA', `https://otro.example/wp-content/uploads/bakata-dropi/${file}.jpg`, 'https://bakata.store/wp-content/uploads/2026/12/x.jpg',
  `https://docs.example/mirror//bakata.store/wp-content/uploads/bakata-dropi/${file}.jpg`, config.uploads + `sub/${file}.jpg`, config.uploads + `${file}.png`, config.uploads + `${file}.jpg/x`, config.uploads + `dropi-0-${h}.jpg`])
  assert.equal(privateUrl(src, config, base), '', src);
const image = (src, editable) => { const a = { src, srcset: 's', sizes: 'z' }; return { a, getAttribute: k => a[k] ?? null, setAttribute: (k, v) => { a[k] = v; }, removeAttribute: k => { delete a[k]; }, closest: () => (editable ? {} : null) }; };
const shown = image(config.uploads + `${file}.jpg`);
assert.equal(show(shown, config, base), true);
assert.deepEqual(shown.a, { src: `${config.handler}?bakata_private_media=${file}.jpg` });
assert.equal(show(shown, config, base), false, 'must settle after one change');
const edited = image(config.uploads + `${file}.jpg`, true);
assert.equal(show(edited, config, base), false);
assert.deepEqual(edited.a, { src: config.uploads + `${file}.jpg`, srcset: 's', sizes: 'z' }, 'editor content must not change');
console.log('PRIVATE_MEDIA_SCRIPT_PASS');
