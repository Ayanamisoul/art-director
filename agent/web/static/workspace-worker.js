/* All workspace requests are handled inside this browser worker. */
const runtime = '/runtime/python/';
let ready;
let queue = Promise.resolve();
let progress;

async function callHost(path, payload) {
  if (path === '/api/client/model') {
    const purpose = JSON.parse(payload).purpose;
    progress?.(purpose === 'judge' ? 'Проверяем содержание…' :
      purpose === 'design' ? 'Анализируем оформление…' : 'Готовим материал…');
  }
  const response = await fetch(path, payload == null ? {cache: 'no-store'} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: payload,
  });
  const body = await response.json().catch(() => ({}));
  return JSON.stringify([response.status, body]);
}
self.callHost = callHost;

async function initialize() {
  const [manifest, source] = await Promise.all([
    fetch('/runtime/packages.json'), fetch('/runtime/workspace.zip'),
  ]);
  if (!manifest.ok || !source.ok) throw new Error('Компоненты браузера недоступны на хосте.');
  const packages = await manifest.json();
  importScripts(runtime + 'pyodide.js');
  const python = await loadPyodide({indexURL: runtime});
  const fs = python.FS;
  fs.mkdir('/materials');
  await python.loadPackage(packages.map(name => name.endsWith('.whl')
    ? new URL(runtime + name, location.origin).href : name));
  python.unpackArchive(await source.arrayBuffer(), 'zip', {extractDir: '/workspace'});
  const request = python.runPython(`
import sys
sys.path.insert(0, '/workspace')
import browser
browser.request
`);
  return {python, request};
}

self.onconnect = event => {
  const port = event.ports[0];
  port.onmessage = ({data}) => {
    if (data.clear) {
      self.close();
      return;
    }
    queue = queue.then(async () => {
      try {
        progress = stage => port.postMessage({id: data.id, stage});
        if (!ready) progress('Запускаем обработку документов…');
        ready ??= initialize().catch(error => { ready = null; throw error; });
        const {python, request} = await ready;
        const [status, headers, bytes] = await request(data.method, data.path, data.query, data.headers, new Uint8Array(data.body));
        port.postMessage({id: data.id, status, headers, bytes}, [bytes.buffer]);
      } catch (error) {
        port.postMessage({id: data.id, error: 'Ошибка локальной обработки. ' + (error.message || error)});
      }
    });
  };
};
