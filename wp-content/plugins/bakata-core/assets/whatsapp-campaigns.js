/* WhatsApp campaigns: the message changes as it is typed, images come from the media library and nothing is confirmed with unsaved changes. */
(() => {
  'use strict';
  /** If the browser cannot open the picture, neither will Meta: say so instead of leaving a gap. */
  function watch(picture) {
    const failed = () => {
      const note = document.createElement('span');
      note.textContent = 'No se pudo abrir esta imagen';
      if (picture.isConnected) picture.replaceWith(note);
    };
    picture.addEventListener('error', failed);
    if (picture.complete && picture.naturalWidth === 0) failed();
  }
  document.querySelectorAll('[data-ca-image] img').forEach(watch);

  const form = document.querySelector('[data-ca-form]');
  if (!form) return;
  const fields = [...form.querySelectorAll('[data-ca-kind]')];
  const texts = fields.filter((field) => field.dataset.caKind !== 'image');
  const send = document.querySelector('[data-ca-send]');
  const dirty = document.querySelector('[data-ca-dirty]');
  const sample = form.dataset.caSample;
  const VARIABLE = '{{primer_nombre}}';
  let last = texts[0];

  const read = (text) => text.replace(/\{\{\s*(primer_nombre|nombre)\s*\}\}/g, (_, which) => (which === 'nombre' ? sample : sample.split(' ')[0])).replace(/\s+/g, ' ').trim();

  function paint(field) {
    const key = field.name.slice('params['.length, -1);
    if (field.dataset.caKind === 'image') {
      const holder = document.querySelector('[data-ca-image]');
      const shown = document.createElement(/^https?:\/\//.test(field.value) ? 'img' : 'span');
      if (shown.tagName === 'IMG') { shown.src = field.value; shown.alt = ''; } else shown.textContent = 'Imagen';
      holder.replaceChildren(shown);
      if (shown.tagName === 'IMG') watch(shown);
      return;
    }
    document.querySelectorAll(`[data-ca-value="${CSS.escape(key)}"]`).forEach((node) => { node.textContent = read(field.value) || `{{${key.split(':')[1]}}}`; });
  }

  function changed() {
    if (send) send.disabled = true;
    if (dirty) dirty.hidden = false;
  }

  /** As if the person had typed it, so that everything that listens to the field finds out. */
  function write(field, value) {
    field.value = value;
    field.dispatchEvent(new Event('input', { bubbles: true }));
  }

  form.addEventListener('input', (event) => { if (fields.includes(event.target)) paint(event.target); changed(); });
  form.addEventListener('focusin', (event) => { if (texts.includes(event.target)) last = event.target; });

  const tool = (label, run) => {
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'button button-small'; button.textContent = label;
    button.addEventListener('click', run);
    return button;
  };
  const tools = document.createElement('div');
  tools.className = 'bk-ca-tools';
  if (last) tools.append(tool('Poner el nombre del cliente', () => {
    const at = last.selectionStart ?? last.value.length;
    write(last, last.value.slice(0, at) + VARIABLE + last.value.slice(last.selectionEnd ?? at));
    last.focus(); last.setSelectionRange(at + VARIABLE.length, at + VARIABLE.length);
  }));
  const image = fields.find((field) => field.dataset.caKind === 'image');
  if (image && window.wp?.media) tools.append(tool('Elegir la imagen de Medios', () => {
    const frame = window.wp.media({ title: 'Imagen de la campaña', library: { type: ['image/jpeg', 'image/png'] }, button: { text: 'Usar esta imagen' }, multiple: false });
    frame.on('select', () => write(image, frame.state().get('selection').first().toJSON().url));
    frame.open();
  }));
  if (tools.childElementCount) fields[0].closest('fieldset').querySelector('.bk-wa-note').after(tools);
})();
