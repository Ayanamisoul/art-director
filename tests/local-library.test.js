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
  assert.equal(workspace.savedPresentations()[0].title, 'First');
  workspace.removeSaved(id);
  assert.equal(workspace.savedPresentations().length, 0);
  assert.equal(localStorage.unrelated, 'preserve');
});
