let sessionId = null;
let presentation = null;
const messagesEl = document.getElementById('messages');
const filesEl = document.getElementById('files');
const form = document.getElementById('form');
const input = document.getElementById('input');
const sendBtn = document.getElementById('send');
input.addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!sendBtn.disabled) form.requestSubmit();
  }
});

function formatReply(container, text) {
  const plain = text.replace(/presentation_[a-f0-9]{32}(?:\.pptx)?/gi, 'презентация')
    .replace(/^#{1,6}\s+(.+)$/gm, '**$1**').replace(/^(\s*)[-*] /gm, '$1• ')
    .replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,]|$)/g, '$1$2');
  for (const token of plain.split(/(\*\*[^*]+\*\*|`[^`]+`)/g)) {
    if (token.startsWith('**') && token.endsWith('**') && token.length > 4) {
      const strong = document.createElement('strong');
      strong.textContent = token.slice(2, -2);
      container.append(strong);
    } else if (token.startsWith('`') && token.endsWith('`') && token.length > 2) {
      const code = document.createElement('code');
      code.textContent = token.slice(1, -1);
      container.append(code);
    } else container.append(token);
  }
}

function addMsg(role, text, tools, validation, saved) {
  const div = document.createElement('div');
  div.className = 'msg ' + role;
  if (role === 'agent') formatReply(div, text || '');
  else div.textContent = text;
  if (validation?.status === 'unavailable') {
    const status = document.createElement('p');
    status.textContent = 'Автоматическая проверка содержания недоступна.';
    div.append(status);
  }
  if (validation && validation.issues && validation.issues.length) {
    const v = document.createElement('div');
    v.className = 'tools';
    v.textContent = (validation.ok ? 'проверено судьёй' : 'судья: ' + validation.issues.join('; '));
    div.appendChild(v);
  }
  if (tools && tools.length) {
    const det = document.createElement('details');
    det.className = 'tools';
    det.innerHTML = '<summary> вызовы инструментов: ' + tools.length + '</summary>';
    const pre = document.createElement('pre');
    pre.textContent = tools.join('\n');
    det.appendChild(pre);
    div.appendChild(det);
  }
  messagesEl.appendChild(div);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  if (saved && saved.presentation) renderSlidesPreview(div, saved.presentation);
  if (saved && saved.html) renderHtmlPreview(div, saved.html);
  return div;
}

function esc(s) { const d = document.createElement('div'); d.textContent = s || ''; return d.innerHTML; }

async function renderSlidesPreview(container, name) {
  const r = await workspace.fetch('/api/presentation/' + encodeURIComponent(name));
  if (!r.ok) return;
  const wrap = document.createElement('div');
  wrap.className = 'pv-wrap';
  // настоящие рендеры слайдов (если готовы) вместо CSS-схемы — они показывают
  // реальный дизайн шаблона, как в PowerPoint
  const pv = await workspace.previews(name).catch(() => ({ready: false}));
  if (pv.ready) {
    if (pv.warning) wrap.append(pv.warning);
    for (let i = 1; i <= pv.count; i++) {
      const img = document.createElement('img');
      img.className = 'pv-shot';
      img.loading = 'lazy';
      workspace.slideUrl(name, i).then(url => { img.src = url; }).catch(() => img.remove());
      img.alt = 'Слайд ' + i;
      wrap.appendChild(img);
    }
    const src = document.createElement('span');
    src.className = 'pv-src';
    src.textContent = 'рендер из файла .pptx';
    wrap.appendChild(src);
  } else {
    const notice = document.createElement('p');
    notice.textContent = 'Предпросмотр слайдов недоступен. Откройте файл в PowerPoint.';
    wrap.appendChild(notice);
  }
  container.appendChild(wrap);
  const btn = document.createElement('a');
  btn.className = 'big-edit-btn';
  btn.href = '/editor/' + encodeURIComponent(name);
  btn.textContent = 'Открыть в редакторе';
  container.appendChild(btn);
  addPdfLink(container, 'presentation', name);
}

function addPdfLink(container, format, name) {
  const button = document.createElement('button');
  button.className = 'pdf-btn';
  button.type = 'button';
  const label = format === 'landing' ? 'Печать / PDF' : 'Скачать PDF';
  button.textContent = label;
  button.onclick = async () => {
    button.disabled = true;
    button.textContent = 'Готовлю PDF…';
    try {
      await workspace.savePdf(format, name);
      button.textContent = label;
    } catch (err) {
      button.textContent = 'Повторить экспорт PDF';
      note(String(err.message || err), true);
    } finally {
      button.disabled = false;
    }
  };
  container.appendChild(button);
}

async function renderHtmlPreview(container, name) {
  const f = document.createElement('iframe');
  f.className = 'landing-pv';
  f.title = 'Предпросмотр лендинга';
  f.setAttribute('sandbox', '');
  try { f.src = await workspace.fileUrl('/files/' + encodeURIComponent(name) + '.html'); }
  catch { return; }
  container.appendChild(f);
  const link = document.createElement('a');
  link.className = 'big-edit-btn';
  link.href = f.src;
  link.target = '_blank';
  link.rel = 'noopener';
  link.textContent = 'Открыть лендинг';
  container.appendChild(link);
  const download = document.createElement('a');
  download.className = 'big-edit-btn';
  download.href = f.src;
  download.download = name + '.html';
  download.textContent = 'Скачать HTML';
  container.appendChild(download);
  addPdfLink(container, 'landing', name);
}

async function refreshFiles() {
  const r = await workspace.fetch('/api/files');
  const data = await r.json();
  filesEl.innerHTML = '';
  data.files.forEach(name => {
    const a = document.createElement('a');
    a.className = 'file-link';
    a.href = '#';
    a.onclick = async event => {
      event.preventDefault();
      try { workspace.download(await workspace.file('/files/' + encodeURIComponent(name)), data.titles?.[name] || name); }
      catch (err) { note(err.message, true); }
    };
    a.textContent = data.titles?.[name] || name;
    a.target = '_blank';
    filesEl.appendChild(a);
    if (name.endsWith('.pptx')) {
      const base = name.replace(/\.pptx$/, '');
      const edit = document.createElement('a');
      edit.className = 'edit-btn';
      edit.href = '/editor/' + encodeURIComponent(base);
      edit.textContent = 'Редактировать';
      filesEl.appendChild(edit);
      const chat = document.createElement('a');
      chat.className = 'chat-btn';
      chat.textContent = 'чат';
      chat.onclick = () => goChat(base);
      filesEl.appendChild(chat);
    }
  });
}

function setPresentation(name) {
  presentation = name;
  const bar = document.getElementById('focusbar');
  if (!name) { bar.className = ''; bar.innerHTML = ''; return; }
  bar.className = 'on';
  bar.innerHTML = 'Правим презентацию ' +
    '<a href="/editor/' + encodeURIComponent(name) + '">открыть в редакторе</a>';
  input.placeholder = 'Например: поменяй заголовок второго слайда на «…» или добавь слайд про цены';
}

async function goChat(name) {
  const r = await workspace.fetch('/api/session/for-presentation', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({name}),
  });
  const data = await r.json();
  if (!r.ok) return note(data.detail, true);
  location.href = '/workspace#' + encodeURIComponent(data.id);
}

// Поддерживаем старые ссылки на чат.
const restoreId = location.hash.slice(1) || new URLSearchParams(location.search).get('session');
window.addEventListener('hashchange', () => location.reload());


async function restoreSession(id) {
  try {
    const r = await workspace.fetch('/api/session/' + encodeURIComponent(id));
    if (!r.ok) { note('Чат недоступен. Начните новый чат.', true); return; }
    const data = await r.json();
    sessionId = data.id;
    setPresentation(data.presentation);
    for (const m of data.messages) {
      if (m.role === 'system' || m.role === 'tool') continue;
      if (m.role === 'user') addMsg('user', m.content);
      else if (m.role === 'assistant' && m.content) addMsg('agent', m.content);
    }
    document.getElementById('outformat').value = data.chosen_format || '';
    document.getElementById('template').value = data.chosen_template || '';
    document.getElementById('landing-profile').value = data.chosen_landing_profile || '';
    document.getElementById('no-template-photos').checked = data.chosen_template_images === 'remove';
    updateFormatControls();
    if (data.saved && (data.saved.presentation || data.saved.html)) {
      addMsg('agent', 'Результат чата', null, data.validation, data.saved);
    }
  } catch (err) {
    console.error('не удалось восстановить сессию:', err);
  }
}

form.addEventListener('submit', async (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text || sendBtn.disabled) return;
  input.value = '';
  sendBtn.disabled = true;
  addMsg('user', text);
  const thinking = addMsg('agent', 'Думаю…');
  try {
    const fontInput = document.getElementById('chat-font');
    const font = fontInput.files.length ? await uploadFont(fontInput.files[0]) : null;
    const r = await workspace.fetch('/api/chat', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({message: text, session_id: sessionId,
        font_id: font?.id,
        template: document.getElementById('template').value,
        template_images: document.getElementById('no-template-photos').checked ? 'remove' : '',
        landing_profile: document.getElementById('landing-profile').value,
        output_format: document.getElementById('outformat').value}),
    }, stage => { thinking.textContent = stage; });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || 'Ошибка сервера');
    sessionId = data.session_id;
    if (sessionId) history.replaceState(null, '', '/workspace#' + encodeURIComponent(sessionId));
    if (data.presentation) setPresentation(data.presentation);
    thinking.remove();
    refreshChats();
    if (data.error) {
      addMsg('agent', 'Ошибка: ' + data.error, data.tools);
      if (!input.value) input.value = text;
    }
    else addMsg('agent', data.answer, data.tools, data.validation, data.saved);
    refreshFiles();
  } catch (err) {
    thinking.textContent = err.message;
    if (!input.value) input.value = text;
  }
  sendBtn.disabled = false;
  input.focus();
});
sendBtn.disabled = false;

refreshFiles();

// ---------- выбор шаблона презентаций ----------
const formatEl = document.getElementById('outformat');
const templateEl = document.getElementById('template');
const profileEl = document.getElementById('landing-profile');
let newestTemplate = '';
function updateFormatControls() {
  document.getElementById('deck-choice').hidden = formatEl.value === 'landing';
  document.getElementById('landing-choice').hidden = formatEl.value === 'presentation';
  const deckTemplate = templateEl.value || newestTemplate;
  document.getElementById('photo-choice').hidden = formatEl.value === 'landing' || !/\.pdf$/i.test(deckTemplate);
}
async function refreshTemplates(selectName) {
  const list = await workspace.fetch('/api/templates').then(r => r.json());
  newestTemplate = list.newest || '';
  const previous = selectName ?? templateEl.value;
  templateEl.replaceChildren(new Option('Авто — по последнему шаблону', ''), new Option('Без шаблона', '__none__'));
  for (const file of list.files) templateEl.add(new Option(file, file));
  templateEl.value = previous;
  updateFormatControls();
}
templateEl.addEventListener('change', async () => {
  updateFormatControls();
  try {
    const response = await workspace.fetch('/api/templates/preferred', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name: templateEl.value})
    });
    if (!response.ok) throw new Error('Не удалось запомнить шаблон для новых чатов.');
  } catch (err) { note(err.message, true); }
});
formatEl.addEventListener('change', updateFormatControls);
async function refreshProfiles(selectName) {
  const styles = await workspace.fetch('/api/landing/profiles').then(r => r.json());
  const previous = selectName ?? profileEl.value;
  profileEl.replaceChildren(new Option('Авто — встроенный стиль или свежий пример', ''));
  for (const [id, label] of Object.entries(styles.profiles)) profileEl.add(new Option(label, id));
  for (const name of styles.examples || []) profileEl.add(new Option(name, name));
  profileEl.value = previous;
}
async function initializeSettings() {
  const [pref, styles] = await Promise.all([
    workspace.fetch('/api/templates/preferred').then(r => r.json()),
    workspace.fetch('/api/landing/profiles').then(r => r.json())
  ]);
  for (const [id, label] of Object.entries(styles.profiles)) profileEl.add(new Option(label, id));
  for (const name of styles.examples || []) profileEl.add(new Option(name, name));
  await refreshTemplates(pref.preferred || '');
  if (restoreId) await restoreSession(restoreId);
}
initializeSettings().catch(err => note('Не удалось загрузить настройки: ' + err.message, true));

// ---------- загрузка файлов: кнопки, drag&drop, вставка из буфера ----------
document.getElementById('up-company').addEventListener('change', e => uploadInput(e));
document.getElementById('up-img').addEventListener('change', e => uploadInput(e));
document.getElementById('up-tpl').addEventListener('change', e => uploadInput(e));

async function uploadInput(e) {
  const files = Array.from(e.target.files || []);
  e.target.value = '';
  for (const file of files) await uploadOne(file);
}

function kindOf(file) {
  const ext = (file.name.split('.').pop() || '').toLowerCase();
  if (['pptx', 'pdf'].includes(ext)) return { url: '/api/templates', label: 'шаблон' };
  if (['html', 'htm'].includes(ext)) return { url: '/api/landing/examples', label: 'пример лендинга' };
  if (['png', 'jpg', 'jpeg', 'webp', 'gif', 'svg', 'bmp'].includes(ext)) return { url: '/api/assets', label: 'изображение' };
  return null;
}

async function uploadOne(file) {
  if (/\.(docx|txt|csv|md)$/i.test(file.name)) {
    try {
      input.value = [input.value, await workspace.companyText(file)].filter(Boolean).join('\n\n');
      input.focus();
    } catch (error) { note(error.message, true); }
    return;
  }
  const kind = kindOf(file);
  if (!kind) {
    note(`Файл «${file.name}» не принят: поддерживаются картинки (png/jpg/webp/gif/svg), шаблоны .pptx/.pdf и пример лендинга .html`, true);
    return;
  }
  const pill = note(` Загружаю «${file.name}» как ${kind.label}…`);
  const fd = new FormData();
  fd.append('file', file);
  try {
    const r = await workspace.fetch(kind.url, { method: 'POST', body: fd });
    const res = await r.json();
    if (res.ok) {
      let text = `Загружен файл «${res.name}».`;
      if (kind.url === '/api/landing/examples') {
        await refreshProfiles(res.name);
        text += res.css_source === 'model'
          ? ' Модель прочитала правила оформления примера.'
          : ' Стиль упрощён: ' + (res.notes || []).join(' ');
        profileEl.value = res.name;
      }
      pill.textContent = text;
      if (kind.url === '/api/templates') await refreshTemplates(res.name);
    } else {
      pill.textContent = ` «${file.name}» не загружен: ${res.detail || 'ошибка сервера'}`;
      pill.classList.add('err');
    }
  } catch (err) {
    pill.textContent = ` «${file.name}» не загружен: ${err}`;
    pill.classList.add('err');
  }
  refreshFiles();
  refreshAssets();
}

function note(text, isError) {
  const div = document.createElement('div');
  div.className = 'msg agent upload' + (isError ? ' err' : '');
  div.textContent = text;
  messagesEl.appendChild(div);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return div;
}

// --- перетаскивание файлов в любое место окна ---
const dropzone = document.getElementById('dropzone');
let dragDepth = 0;
const hasFiles = e => Array.from((e.dataTransfer && e.dataTransfer.types) || []).includes('Files');

window.addEventListener('dragenter', e => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  dragDepth++;
  dropzone.classList.add('on');
});
window.addEventListener('dragover', e => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = 'copy';
});
window.addEventListener('dragleave', e => {
  if (!hasFiles(e)) return;
  if (--dragDepth <= 0) { dragDepth = 0; dropzone.classList.remove('on'); }
});
window.addEventListener('drop', async e => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  dragDepth = 0;
  dropzone.classList.remove('on');
  for (const file of Array.from(e.dataTransfer.files)) await uploadOne(file);
});

// --- вставка скриншота из буфера (Ctrl+V) ---
document.addEventListener('paste', async e => {
  const items = Array.from((e.clipboardData && e.clipboardData.items) || []);
  const images = items.filter(i => i.type.startsWith('image/'));
  if (!images.length) return;
  e.preventDefault();
  for (const [index, item] of images.entries()) {
    const blob = item.getAsFile();
    if (!blob) continue;
    const ext = (blob.type.split('/')[1] || 'png').replace('jpeg', 'jpg');
    const stamp = new Date().toISOString().slice(11, 19).replace(/:/g, '-');
    await uploadOne(new File([blob], `вставка-${stamp}${index ? '-' + index : ''}.${ext}`, { type: blob.type }));
  }
});

// ---------- список чатов: открыть / удалить ----------
async function refreshChats() {
  const r = await workspace.fetch('/api/sessions');
  const data = await r.json();
  const box = document.getElementById('chats');
  box.innerHTML = '';
  data.sessions.forEach(s => {
    const row = document.createElement('div');
    row.className = 'chat-item';
    const a = document.createElement('a');
    a.className = 'title';
    a.href = '/workspace#' + encodeURIComponent(s.id);
    a.textContent = s.preview || 'Новый чат';
    const del = document.createElement('button');
    del.className = 'del';
    del.title = 'Удалить чат';
    del.textContent = '×';
    del.onclick = async () => {
      if (!confirm('Удалить этот чат? История пропадёт (файлы презентаций останутся).')) return;
      await workspace.fetch('/api/session/' + encodeURIComponent(s.id), { method: 'DELETE' });
      if (sessionId === s.id) location.href = '/';
      else refreshChats();
    };
    row.appendChild(a);
    row.appendChild(del);
    box.appendChild(row);
  });
  if (!data.sessions.length) box.innerHTML = '<div class="hint">Пока пусто — чаты появятся после первого сообщения.</div>';
}
refreshChats();


// ---------- картинки пользователя: список + удаление ----------
async function refreshAssets() {
  const r = await workspace.fetch('/api/assets');
  const data = await r.json();
  const box = document.getElementById('assets');
  box.innerHTML = '';
  data.files.forEach(name => {
    const row = document.createElement('div');
    row.className = 'asset-item';
    const img = document.createElement('img');
    workspace.fileUrl('/assets/' + encodeURIComponent(name)).then(url => { img.src = url; }).catch(() => {});
    const span = document.createElement('span');
    span.textContent = name;
    const del = document.createElement('button');
    del.className = 'del';
    del.title = 'Удалить картинку';
    del.textContent = '×';
    del.onclick = async () => {
      if (!confirm('Удалить картинку «' + name + '»? Из слайдов она не пропадёт — только из активов.')) return;
      await workspace.fetch('/api/assets/' + encodeURIComponent(name), { method: 'DELETE' });
      refreshAssets();
    };
    row.appendChild(img); row.appendChild(span); row.appendChild(del);
    box.appendChild(row);
  });
  if (!data.files.length) box.innerHTML = '<div class="hint">Картинок нет.</div>';
}
refreshAssets();
