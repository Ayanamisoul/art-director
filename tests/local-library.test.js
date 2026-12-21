const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const source = readFileSync(join(__dirname, '../agent/web/static/local-workspace.js'), 'utf8');

test('quota failure leaves the previous local copy and current download intact', async () => {
  const id = 'a'.repeat(32);
  const localStorage = {unrelated: 'preserve'};
  let full = false;
  Object.defineProperties(localStorage, {
    getItem: {value(key) { return this[key] ?? null; }},
    setItem: {value(key, value) {
      if (full) throw new DOMException('Full', 'QuotaExceededError');
      this[key] = value;
    }},
    removeItem: {value(key) { delete this[key]; }},
  });
  const sessionStorage = {getItem: () => JSON.stringify({id}), setItem() {}};
  const notice = {classList: {toggle() {}}};
  class SharedWorker {
    constructor() {
      this.port = {postMessage(message) {
        const copy = JSON.stringify({id, title: full ? 'Second' : 'First', slides: 3, archive: 'data'});
        this.onmessage({data: {id: message.id, copy, status: 200, headers: [], bytes: 'file ready'}});
      }};
    }
  }
  const window = {SharedWorker, addEventListener() {}, dispatchEvent() {}};
  const document = {addEventListener() {}, querySelector: () => ({querySelector: () => notice})};
  const workspace = vm.runInNewContext(source + '\nworkspace', {
    localStorage, sessionStorage, SharedWorker, window, document, Request, Response, URL, Event, FormData,
  });
  const save = () => workspace.fetch('https://example.test/api/create-presentation', {method: 'POST'});
  assert.equal((await save()).headers.get('x-local-copy'), 'saved');
  full = true;
  const response = await save();
  assert.equal(response.headers.get('x-local-copy'), 'failed');
  assert.equal(await response.text(), 'file ready');
  assert.match(notice.textContent, /Недостаточно места/);
  assert.equal((await workspace.savedPresentations())[0].title, 'First');
  await workspace.removeSaved(id);
  assert.equal((await workspace.savedPresentations()).length, 0);
  assert.equal(localStorage.unrelated, 'preserve');
});

test('a large copy survives in the local library and reopens after reload', async () => {
  const id = 'b'.repeat(32);
  const title = 'Презентация с фотографиями';
  const values = {unrelated: 'preserve'};
  Object.defineProperties(values, {
    getItem: {value(key) { return this[key] ?? null; }},
    setItem: {value(key, value) {
      if (JSON.parse(value).archive) throw new DOMException('Full', 'QuotaExceededError');
      this[key] = value;
    }},
    removeItem: {value(key) { delete this[key]; }},
  });

  const tables = {copies: new Map(), archives: new Map()};
  const indexedDB = {open() {
    const request = {result: {transaction() {
      const tx = {objectStore(name) {
        const table = tables[name];
        return {
          put(value, key = value.id) { table.set(key, value); },
          get(key) { return {result: table.get(key)}; },
          getAll() { return {result: [...table.values()]}; },
          delete(key) { table.delete(key); },
        };
      }};
      queueMicrotask(() => tx.oncomplete());
      return tx;
    }}};
    queueMicrotask(() => request.onsuccess());
    return request;
  }};

  let restored;
  class SharedWorker {
    constructor() {
      this.port = {postMessage(message) {
        if (message.restore) {
          restored = message.restore;
          this.onmessage({data: {id: message.id, status: 200, bytes: JSON.stringify({title})}});
          return;
        }
        const copy = JSON.stringify({id, title, slides: 14, archive: 'archive data'});
        this.onmessage({data: {id: message.id, copy, status: 200, headers: [], bytes: 'file ready'}});
      }};
    }
  }
  const sessionStorage = {getItem: () => JSON.stringify({id}), setItem() {}};
  const notice = {classList: {toggle() {}}};
  const window = {SharedWorker, addEventListener() {}, dispatchEvent() {}};
  const document = {addEventListener() {}, querySelector: () => ({querySelector: () => notice})};
  const loadWorkspace = () => vm.runInNewContext(source + '\nworkspace', {
    localStorage: values, indexedDB, sessionStorage, SharedWorker, window, document, Request, Response, URL, Event, FormData,
  });
  const workspace = loadWorkspace();
  const response = await workspace.fetch('https://example.test/api/create-presentation', {method: 'POST'});
  assert.equal(response.headers.get('x-local-copy'), 'saved');
  assert.equal(JSON.parse(values['art-director:deck:v1:' + id]).archive, undefined);
  const reloaded = loadWorkspace();
  assert.equal((await reloaded.savedPresentations())[0].title, title);
  assert.equal((await reloaded.openSaved(id)).title, title);
  assert.equal(restored.archive, 'archive data');
  await reloaded.removeSaved(id);
  assert.equal((await reloaded.savedPresentations()).length, 0);
  assert.equal(values.unrelated, 'preserve');
});
