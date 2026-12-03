/* All workspace requests are handled inside this browser worker. */
const runtime = '/runtime/python/';
let ready;
let queue = Promise.resolve();

async function callHost(path, payload) {
  const response = await fetch(path, payload == null ? {cache: 'no-store'} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: payload,
  });
  const body = await response.json().catch(() => ({}));
  return JSON.stringify([response.status, body]);
}
self.callHost = callHost;

function sync(fs, populate) {
  return new Promise((resolve, reject) => fs.syncfs(populate, error => error ? reject(error) : resolve()));
}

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
  fs.mount(fs.filesystems.IDBFS, {}, '/materials');
  await sync(fs, true);
  await python.loadPackage(packages.map(name => name.endsWith('.whl')
    ? new URL(runtime + name, location.origin).href : name));
  python.unpackArchive(await source.arrayBuffer(), 'zip', {extractDir: '/workspace'});
  const request = python.runPython(`
import sys
sys.path.insert(0, '/workspace')
import browser
browser.restore_sessions()
browser.request
`);
  return {python, request};
}

self.onconnect = event => {
  const port = event.ports[0];
  port.onmessage = ({data}) => {
    queue = queue.then(async () => {
      try {
        ready ??= initialize().catch(error => { ready = null; throw error; });
        const {python, request} = await ready;
        const [status, headers, bytes] = await request(data.method, data.path, data.query, data.headers, new Uint8Array(data.body));
        if (data.method !== 'GET' && data.method !== 'HEAD') {
          python.runPython('browser.store_sessions()');
          await sync(python.FS, false);
        }
        port.postMessage({id: data.id, status, headers, bytes}, [bytes.buffer]);
      } catch (error) {
        port.postMessage({id: data.id, error: 'Ошибка локальной обработки. ' + (error.message || error)});
      }
    });
  };
};
