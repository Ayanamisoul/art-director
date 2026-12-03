const workspace = (() => {
  let connection;
  let sequence = 0;
  let printFrame;
  const pending = new Map();
  const decks = new Map();

  function send(data) {
    if (!connection) {
      if (!('SharedWorker' in window)) throw new Error('Включите поддержку SharedWorker или откройте сайт в другом браузере.');
      const worker = new SharedWorker('/static/workspace-worker.js', {name: 'art-director'});
      worker.onerror = () => {
        for (const {reject} of pending.values()) reject(new Error('Не удалось запустить обработку в браузере.'));
        pending.clear();
        connection = null;
      };
      connection = worker.port;
      connection.onmessage = ({data: result}) => {
        const request = pending.get(result.id);
        if (!request) return;
        pending.delete(result.id);
        if (result.error) request.reject(new Error(result.error));
        else request.resolve(new Response(result.bytes, {status: result.status, headers: result.headers}));
      };
    }
    const id = ++sequence;
    return new Promise((resolve, reject) => {
      pending.set(id, {resolve, reject});
      connection.postMessage({...data, id}, [data.body]);
    });
  }

  async function localFetch(input, init) {
    const request = new Request(input, init);
    const url = new URL(request.url);
    const body = await request.arrayBuffer();
    return send({method: request.method, path: decodeURIComponent(url.pathname), query: url.search.slice(1),
      headers: JSON.stringify([...request.headers]), body});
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
    const current = {presentation, version, ppt};
    decks.set(name, current);
    return current;
  }

  async function previews(name) {
    const {presentation, version} = await loadDeck(name);
    return {ready: true, count: presentation.slides.length, version};
  }

  async function slideUrl(name, page) {
    const {presentation, ppt} = await loadDeck(name);
    const blob = await ppt.slideToPng(presentation, presentation.slides[page - 1]);
    return URL.createObjectURL(blob);
  }

  async function savePdf(format, name) {
    if (format === 'presentation') {
      const [{presentation}, {presentationToPdf}] = await Promise.all([loadDeck(name), import('@web-ppt/core/pdf')]);
      download(await presentationToPdf(presentation), name + '.pdf');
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

  return {fetch: localFetch, file, fileUrl, download, previews, slideUrl, savePdf};
})();
