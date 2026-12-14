const workspace = (() => {
  let connection;
  const sessionKey = 'art-workspace-v2';
  const lifetime = 60 * 60 * 1000;
  let session = JSON.parse(sessionStorage.getItem(sessionKey) || 'null');
  if (!session || session.expiresAt <= Date.now()) {
    const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
    session = {id, expiresAt: Date.now() + lifetime};
    sessionStorage.setItem(sessionKey, JSON.stringify(session));
  }

  function clear() {
    if (sessionStorage.getItem(sessionKey) !== JSON.stringify(session)) return;
    connection?.postMessage({clear: true});
    sessionStorage.removeItem(sessionKey);
    location.replace('/');
  }

  function checkExpiry() {
    if (Date.now() >= session.expiresAt || sessionStorage.getItem(sessionKey) !== JSON.stringify(session)) {
      location.replace('/');
    }
  }
  setTimeout(clear, session.expiresAt - Date.now());
  window.addEventListener('pageshow', checkExpiry);
  document.addEventListener('visibilitychange', checkExpiry);
  document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('clear-workspace')?.addEventListener('click', () => {
      if (confirm('Удалить все материалы и чаты этой вкладки? Скачанные файлы сохранятся.')) clear();
    });
  });
  let sequence = 0;
  let printFrame;
  const pending = new Map();
  const decks = new Map();

  function connect() {
    if (!connection) {
      if (!('SharedWorker' in window)) throw new Error('Включите поддержку SharedWorker или откройте сайт в другом браузере.');
      const worker = new SharedWorker('/static/workspace-worker.js', {name: 'art-' + session.id, extendedLifetime: true});
      worker.onerror = () => {
        for (const {reject} of pending.values()) reject(new Error('Не удалось запустить обработку в браузере.'));
        pending.clear();
        connection = null;
      };
      connection = worker.port;
      connection.onmessage = ({data: result}) => {
        if (result.stage === 'expired') return clear();
        const request = pending.get(result.id);
        if (result.stage) {
          request?.onProgress?.(result.stage);
          return;
        }
        if (!request) return;
        pending.delete(result.id);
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
      connection.postMessage({...data, id, expiresAt: session.expiresAt}, [data.body]);
    });
  }

  async function localFetch(input, init, onProgress) {
    if (Date.now() >= session.expiresAt) throw new Error('Время сессии истекло.');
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

  return {fetch: localFetch, companyText, file, fileUrl, download, previews, slideUrl, savePdf};
})();
