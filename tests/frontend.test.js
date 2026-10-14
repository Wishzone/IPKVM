// Event-level regressions with no real browser or USB side effects.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function harness(secure = false, keyboard = undefined) {
  const elements = new Map(), listeners = {}, docListeners = {}, shortcuts = [];
  const document = {activeElement: null, fullscreenElement: null, pointerLockElement: null, hidden: false,
    addEventListener(name, fn) { docListeners[name] = fn; },
    getElementById(id) { if (!elements.has(id)) elements.set(id, element(id)); return elements.get(id); },
    querySelectorAll(selector) { return selector === '[data-shortcut]' ? shortcuts : [...shortcuts, this.getElementById('release-keys'), this.getElementById('fs-reset')]; },
    exitPointerLock() { this.pointerLockElement = null; docListeners.pointerlockchange?.(); },
    async exitFullscreen() { this.fullscreenElement = null; docListeners.fullscreenchange?.(); },
  };
  function element(id) {
    return {id, disabled: false, textContent: '', firstChild: {textContent: ''}, dataset: {}, style: {setProperty() {}},
      classList: {toggle() {}, add() {}, remove() {}}, handlers: {}, value: id === 'mouse-mode' ? 'absolute' : '1280',
      addEventListener(name, fn) { this.handlers[name] = fn; }, closest() { return null; },
      focus() { document.activeElement = this; }, removeAttribute() {},
      getBoundingClientRect() { return {left: 0, top: 0, width: 1280, height: 720}; },
      async requestFullscreen() { document.fullscreenElement = this; docListeners.fullscreenchange?.(); },
      requestPointerLock() { document.pointerLockElement = this; return Promise.resolve(); },
    };
  }
  for (const key of ['esc', 'tab', 'f5']) { const button = element(key); button.dataset.shortcut = key; shortcuts.push(button); }
  const sockets = [];
  class WebSocket {
    static OPEN = 1;
    constructor() { this.readyState = 1; this.bufferedAmount = 0; this.sent = []; sockets.push(this); }
    send(data) { this.sent.push(JSON.parse(data)); }
    close() { this.readyState = 3; this.onclose?.(); }
  }
  const context = {document, navigator: {keyboard}, WebSocket, Set, Boolean, Number, JSON, Math, Date,
    location: {protocol: 'http:', host: 'localhost:8091'}, console,
    window: {isSecureContext: secure, addEventListener(name, fn) { listeners[name] = fn; }},
    setInterval() {}, setTimeout() {}, clearTimeout() {},
    fetch: async () => ({status: 200, ok: true, json: async () => ({video: {signal: false}, hid: {connected: true}})}),
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../web/app.js'), 'utf8'), context);
  const socket = sockets[0];
  function state(active) { socket.onmessage({data: JSON.stringify({type: 'state', hid: {controlling: active}})}); }
  function key(type, code) { const event = {code, repeat: false, isComposing: false, preventDefault() { this.prevented = true; }}; listeners[type](event); return event; }
  return {document, listeners, docListeners, elements, shortcuts, socket, state, key, stage: document.getElementById('stage')};
}

test('fullscreen requests control and waits for server acknowledgement', async () => {
  const h = harness();
  await h.elements.get('fullscreen').onclick();
  assert.equal(h.socket.sent.at(-1).type, 'acquire');
  h.key('keydown', 'KeyA');
  assert.equal(h.socket.sent.at(-1).type, 'acquire');
  h.state(true);
  assert.equal(h.document.activeElement, h.stage);
  assert.equal(h.elements.get('fs-state').textContent, '正在控制');
});
test('Escape is forwarded in relative mouse mode with pointer lock', () => {
  const h = harness(); h.state(true);
  h.elements.get('mouse-mode').value = 'relative'; h.document.pointerLockElement = h.stage;
  h.key('keydown', 'Escape'); h.key('keyup', 'Escape');
  assert.deepEqual(h.socket.sent.slice(-2), [{type:'key', code:'Escape', down:true}, {type:'key', code:'Escape', down:false}]);
});
test('toolbar buttons send shortcuts without forwarding mouse clicks', () => {
  const h = harness(); h.state(true);
  const button = h.shortcuts[0]; button.closest = () => button;
  h.stage.handlers.mousedown({target: button, buttons: 1, preventDefault() { throw new Error('forwarded toolbar click'); }});
  button.onclick();
  assert.deepEqual(h.socket.sent.at(-1), {type:'shortcut', name:'esc'});
});
test('keyup is delivered after focus moves and fullscreen exit releases held keys', async () => {
  const h = harness(); h.state(true); h.key('keydown', 'ShiftLeft');
  h.document.activeElement = h.elements.get('fullscreen'); h.key('keyup', 'ShiftLeft');
  assert.deepEqual(h.socket.sent.at(-1), {type:'key', code:'ShiftLeft', down:false});
  await h.elements.get('fullscreen').onclick();
  await h.document.exitFullscreen();
  assert.deepEqual(h.socket.sent.at(-1), {type:'reset'});
});
test('keyboard capture unlocks after release while permission promise is pending', async () => {
  let resolve, unlocks = 0;
  const h = harness(true, {lock: () => new Promise(r => resolve = r), unlock() { unlocks++; }});
  await h.elements.get('fullscreen').onclick(); h.state(true);
  h.elements.get('fs-control').onclick();
  resolve(); await new Promise(setImmediate);
  assert.ok(unlocks >= 2);
  assert.equal(h.elements.get('fs-state').textContent, '观看模式');
});
test('losing window focus releases input and disables virtual keys', () => {
  const h = harness(); h.state(true); h.key('keydown', 'KeyW'); h.listeners.blur();
  assert.deepEqual(h.socket.sent.at(-1), {type:'release'});
  assert.ok(h.shortcuts.every(button => button.disabled));
});
