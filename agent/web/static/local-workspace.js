const workspace = (() => {
  let connection;
  const sessionKey = 'art-workspace-v2';
  const copyPrefix = 'art-director:deck:v1:';
  let previous;
  let temporary = false;
  try { previous = JSON.parse(sessionStorage.getItem(sessionKey)); }
  catch { temporary = true; }
  const workspaceId = previous?.id || Array.from(crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2, '0')).join('');
  const session = JSON.stringify({id: workspaceId});
  try { sessionStorage.setItem(sessionKey, session); }
  catch { temporary = true; }

  function storageNotice(message, error = false) {
    const header = document.querySelector('.site-header');
    if (!header) return;
    let notice = header.querySelector('.storage-notice');
    if (!notice) {
      notice = document.createElement('span');
      notice.className = 'storage-notice';
      notice.setAttribute('role', 'status');
      header.append(notice);
    }
    notice.classList.toggle('failed', error);
    notice.textContent = message;
  }

  function copyKeys() {
    return Object.keys(localStorage).filter(key => key.startsWith(copyPrefix));
  }

  let libraryDb;

  function openLibraryDb() {
    libraryDb ??= new Promise((resolve, reject) => {
      const request = indexedDB.open('art-director-library', 1);
      request.onupgradeneeded = () => {
        request.result.createObjectStore('copies', {keyPath: 'id'});
        request.result.createObjectStore('archives');
      };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
      request.onblocked = () => reject(new Error('Хранилище занято в другой вкладке.'));
    }).catch(error => {
      libraryDb = undefined;
      throw error;
    });
    return libraryDb;
  }

  async function libraryOperation(mode, operation) {
    const db = await openLibraryDb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(['copies', 'archives'], mode);
      const request = operation(tx.objectStore('copies'), tx.objectStore('archives'));
      tx.oncomplete = () => resolve(request?.result);
      tx.onabort = () => reject(tx.error || new Error('Операция с копией прервана.'));
    });
  }

  function localCopy(key) {
    const copy = JSON.parse(localStorage.getItem(key));
    return copy && /^[0-9a-f]{32}$/.test(copy.id) && key === copyPrefix + copy.id ? copy : null;
  }

  async function savedPresentations() {
    const entries = new Map();
    try {
      for (const key of copyKeys()) {
        try {
          const copy = localCopy(key);
          if (!copy) continue;
          const {id, title, slides, updated} = copy;
          entries.set(id, {id, title, slides, updated});
        } catch { storageNotice('Одна из копий не читается. Остальные доступны.', true); }
      }
    } catch { /* IndexedDB may still be available. */ }
    try {
      for (const entry of await libraryOperation('readonly', copies => copies.getAll())) {
        if (!entries.has(entry.id) || entries.get(entry.id).updated < entry.updated) entries.set(entry.id, entry);
      }
    } catch { /* Keep access to copies in localStorage. */ }
    return [...entries.values()].sort((a, b) => b.updated - a.updated);
  }

  async function storeCopy(result) {
    let localError;
    try {
      if (result.copyError) throw new Error('archive');
      const {id, title, slides, archive} = JSON.parse(result.copy);
      if (!/^[0-9a-f]{32}$/.test(id) || !archive) throw new Error('archive');
      const entry = {id, title, slides, updated: Date.now()};
      try {
        localStorage.setItem(copyPrefix + id, JSON.stringify({...entry, archive}));
      } catch (error) {
        localError = error;
        await libraryOperation('readwrite', (copies, archives) => {
          copies.put(entry);
          archives.put(archive, id);
        });
        // Keep the index in localStorage when there is room. The catalog can
        // still read the durable IndexedDB entry if localStorage is full.
        try { localStorage.setItem(copyPrefix + id, JSON.stringify(entry)); }
        catch { /* The archive and its metadata are already committed. */ }
      }
    } catch (error) {
      console.warn('Presentation copy could not be saved:', error.name, error.message);
      const reason = error.name === 'QuotaExceededError' ||
        (error.name === 'ReferenceError' && localError?.name === 'QuotaExceededError') ?
        'Недостаточно места в браузере.' : 'Не удалось сохранить копию в браузере.';
      storageNotice(reason + ' Скачайте текущую версию PPTX до закрытия вкладки.', true);
      return false;
    }
    storageNotice('Презентация сохранена в этом браузере');
    window.dispatchEvent(new Event('library-change'));
    return true;
  }

  async function openSaved(id) {
    let copy;
    try { copy = localCopy(copyPrefix + id); }
    catch { /* A large copy may live entirely in IndexedDB. */ }
    let entry;
    try { entry = await libraryOperation('readonly', copies => copies.get(id)); }
    catch { /* A complete copy in localStorage remains usable. */ }
    const archive = entry && (!copy?.archive || entry.updated >= copy.updated) ?
      await libraryOperation('readonly', (_, archives) => archives.get(id)) : copy?.archive;
    if (!archive) throw new Error('Сохранённая копия недоступна.');
    const response = await send({restore: {id, archive}});
    return response.json();
  }

  async function removeSaved(id) {
    let localFailure;
    try { localStorage.removeItem(copyPrefix + id); }
    catch (error) { localFailure = error; }
    try {
      await libraryOperation('readwrite', (copies, archives) => {
        copies.delete(id);
        archives.delete(id);
      });
    } catch (error) {
      if (localFailure || (error.name !== 'ReferenceError' && error.name !== 'SecurityError')) throw error;
    }
    if (localFailure) throw localFailure;
    window.dispatchEvent(new Event('library-change'));
  }

  async function clear() {
    if (!temporary && sessionStorage.getItem(sessionKey) !== session) return;
    try {
      for (const key of copyKeys()) localStorage.removeItem(key);
      await libraryOperation('readwrite', (copies, archives) => {
        copies.clear();
        archives.clear();
      }).catch(error => {
        if (error.name !== 'ReferenceError' && error.name !== 'SecurityError') throw error;
      });
    } catch {
      storageNotice('Браузер заблокировал очистку. Проверьте настройки данных сайта.', true);
      return;
    }
    pending.clear();
    connection?.postMessage({clear: true});
    if (!temporary) sessionStorage.removeItem(sessionKey);
    location.replace('/');
  }

  function checkSession() {
    if (!temporary && sessionStorage.getItem(sessionKey) !== session) {
      location.replace('/');
    }
  }
  window.addEventListener('pageshow', checkSession);
  document.addEventListener('visibilitychange', checkSession);
  document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('clear-workspace')?.addEventListener('click', () => {
      if (confirm('Удалить все сохранённые презентации этого сайта в браузере и материалы текущей вкладки? Скачанные файлы сохранятся.')) clear();
    });
  });
  let sequence = 0;
  let printFrame;
  const pending = new Map();
  const decks = new Map();

  function connect() {
    if (!connection) {
      if (!('SharedWorker' in window)) throw new Error('Включите поддержку SharedWorker или откройте сайт в другом браузере.');
      const worker = new SharedWorker('/static/workspace-worker.js', {name: 'art-' + workspaceId, extendedLifetime: true});
      worker.onerror = () => {
        for (const {reject} of pending.values()) reject(new Error('Не удалось запустить обработку в браузере.'));
        pending.clear();
        connection = null;
      };
      connection = worker.port;
      connection.onmessage = async ({data: result}) => {
        const request = pending.get(result.id);
        if (result.stage) {
          request?.onProgress?.(result.stage);
          return;
        }
        if (!request) return;
        pending.delete(result.id);
        if (result.copy || result.copyError) {
          const saved = await storeCopy(result);
          result.headers.push(['x-local-copy', saved ? 'saved' : 'failed']);
        }
        if (result.error) request.reject(new Error(result.error));
        else request.resolve(new Response(result.bytes, {status: result.status, headers: result.headers}));
      };
    }
  }

  // Держим worker при переходе из редактора на форму даже до следующей загрузки.
  if ('SharedWorker' in window) connect();

  function send(data, onProgress) {
    connect();
    const id = ++sequence;
    return new Promise((resolve, reject) => {
      pending.set(id, {resolve, reject, onProgress});
      connection.postMessage({...data, id, workspaceId}, data.body ? [data.body] : []);
    });
  }

  async function localFetch(input, init, onProgress) {
    if (input !== '/api/searchable-pdf' && init?.body instanceof FormData) {
      for (const value of init.body.values()) {
        if (value instanceof File && value.size > 32 * 1024 * 1024) {
          throw new Error('Размер файла превышает 32 МБ.');
        }
      }
    }
    const request = new Request(input, init);
    const url = new URL(request.url);
    const body = await request.arrayBuffer();
    return send({method: request.method, path: decodeURIComponent(url.pathname), query: url.search.slice(1),
      headers: JSON.stringify([...request.headers]), body}, onProgress);
  }

  async function companyText(file) {
    const body = new FormData();
    body.append('file', file);
    const response = await localFetch('/api/company-text', {method: 'POST', body});
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail);
    return result.text;
  }

  async function file(path) {
    const response = await localFetch(path);
    if (!response.ok) throw new Error('Файл недоступен в этом браузере.');
    return response.blob();
  }

  async function fileUrl(path) {
    return URL.createObjectURL(await file(path));
  }

  function download(blob, name) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 10_000);
  }

  // Координаты строк для поиска в PDF и проверки пересечений при предпросмотре.
  function slideLayout(ppt, presentation, slide) {
    const lines = [];
    const boxes = [];
    let overflow = false;
    function textBox(text, x, y, w, h, options = {}) {
      if (!text || w <= 0 || h <= 0) return;
      const layout = ppt.layoutText(text, w, h, {...options, includeCarets: false});
      for (const line of layout.lines) {
        const value = line.segments.map(segment => segment.text).join('');
        if (!value.trim()) continue;
        const left = x + line.x;
        const top = y + line.y;
        const right = left + line.width;
        const bottom = top + line.height;
        if (right > presentation.width + 3 || left < -3 || top < -3 || bottom > presentation.height + 3 ||
            (layout.overflow && (bottom > y + h + 5 || right > x + w + 5))) overflow = true;
        if (boxes.some(box => Math.min(box.right, right) - Math.max(box.left, left) > 5 &&
            Math.min(box.bottom, bottom) - Math.max(box.top, top) > line.height * 0.35)) overflow = true;
        boxes.push({left, top, right, bottom});
        lines.push([value, left / presentation.width, (y + line.baseline) / presentation.height,
          line.width / presentation.width, line.height / presentation.height]);
      }
    }
    function visit(element, offsetX = 0, offsetY = 0) {
      const x = element.x + offsetX;
      const y = element.y + offsetY;
      if (element.kind === 'group') {
        for (const child of element.children) visit(ppt.placeGroupChild(element, child), x, y);
      } else if (element.kind === 'table') {
        let top = y;
        for (const [i, row] of element.rows.entries()) {
          let left = x;
          for (const [j, cell] of row.cells.entries()) {
            const width = element.colWidths.slice(j, j + (cell.colSpan || 1)).reduce((a,b) => a+b, 0);
            const height = element.rows.slice(i, i + (cell.rowSpan || 1)).reduce((a,b) => a+b.height, 0);
            if (!cell.merged) textBox(cell.text, left, top, width, height, {insets: cell.margins, anchor: cell.vAlign});
            left += element.colWidths[j];
          }
          top += row.height;
        }
      } else if (element.kind === 'shape') {
        textBox(element.text, x, y, element.w, element.h);
      }
    }
    for (const element of slide.elements) visit(element);
    return {lines, overflow};
  }

  async function loadDeck(name) {
    const key = encodeURIComponent(name);
    const [response, ppt] = await Promise.all([
      localFetch('/files/' + key + '.pptx'), import('@web-ppt/core'),
    ]);
    if (!response.ok) throw new Error('Презентация недоступна в этом браузере.');
    const version = response.headers.get('etag');
    if (decks.get(name)?.version === version) return decks.get(name);
    decks.get(name)?.presentation.dispose?.();
    const presentation = await ppt.parse(await response.blob());
    const layout = presentation.slides.map(slide => slideLayout(ppt, presentation, slide));
    const current = {presentation, version, ppt, layout};
    decks.set(name, current);
    return current;
  }

  async function previews(name) {
    const {presentation, version, layout} = await loadDeck(name);
    const pages = layout.flatMap((page, index) => page.overflow ? [index + 1] : []);
    const warning = pages.length ? 'Проверьте границы текста и наложения на слайдах ' + pages.join(', ') + '.' : '';
    return {ready: true, count: presentation.slides.length, version, warning};
  }

  async function slideUrl(name, page) {
    const {presentation, ppt} = await loadDeck(name);
    const blob = await ppt.slideToPng(presentation, presentation.slides[page - 1]);
    return URL.createObjectURL(blob);
  }

  async function savePdf(format, name) {
    if (format === 'presentation') {
      const [{presentation, layout}, {presentationToPdf}, deck] = await Promise.all([
        loadDeck(name), import('@web-ppt/core/pdf'), localFetch('/api/presentation/' + encodeURIComponent(name)).then(r => r.json())
      ]);
      const body = new FormData();
      body.append('file', await presentationToPdf(presentation, {skipHidden: false}), 'slides.pdf');
      body.append('layout', JSON.stringify(layout.map(page => page.lines)));
      const pdf = await localFetch('/api/searchable-pdf', {method: 'POST', body});
      if (!pdf.ok) throw new Error('Не удалось подготовить текстовый слой PDF.');
      download(await pdf.blob(), (deck.title || name) + '.pdf');
      return;
    }
    printFrame?.dispose();
    const url = await fileUrl('/files/' + encodeURIComponent(name) + '.html');
    const frame = document.createElement('iframe');
    frame.setAttribute('sandbox', 'allow-same-origin allow-modals');
    frame.setAttribute('title', 'Печать лендинга');
    frame.style.cssText = 'position:fixed;inset:auto 0 0 auto;width:1px;height:1px;border:0';
    frame.src = url;
    function dispose() {
      frame.remove();
      URL.revokeObjectURL(url);
      if (printFrame?.dispose === dispose) printFrame = undefined;
    }
    printFrame = {dispose};
    await new Promise((resolve, reject) => {
      frame.onload = async () => {
        try {
          await frame.contentDocument.fonts.ready;
          frame.contentWindow.addEventListener('afterprint', dispose, {once: true});
          frame.contentWindow.print();
          resolve();
        } catch (error) { dispose(); reject(error); }
      };
      document.body.append(frame);
    });
  }

  return {fetch: localFetch, savedPresentations, openSaved, removeSaved, companyText, file, fileUrl, download, previews, slideUrl, savePdf};
})();
