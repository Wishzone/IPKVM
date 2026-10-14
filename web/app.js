const $ = id => document.getElementById(id);
const stage = $('stage'), screen = $('screen');
const heldKeys = new Set();
let ws = null, controlling = false, buttons = 0, pending = null;
let reconnect = null, streamStarted = false, toastTimer;
let keyboardLocked = false, keyboardLockPending = false, keyboardGeneration = 0;

function toast(message) {
  $('toast').textContent = message;
  $('toast').classList.add('visible');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('toast').classList.remove('visible'), 3500);
}
function send(data) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return false;
  if (ws.bufferedAmount > 32768) { ws.close(); return false; }
  ws.send(JSON.stringify(data));
  return true;
}
function resetInputs() {
  pending = null; buttons = 0; heldKeys.clear();
  if (controlling) send({type: 'reset'});
}
function keyboardNote() {
  const available = window.isSecureContext && typeof navigator.keyboard?.lock === 'function';
  $('fs-keyboard').disabled = !controlling || !available || keyboardLockPending;
  $('fs-keyboard').textContent = keyboardLocked ? '实体键盘已捕获'
    : keyboardLockPending ? '等待键盘捕获…' : '捕获实体键盘';
  $('fs-keyboard-note').textContent = keyboardLocked
    ? '短按 Esc 发送到远端；按住 Esc 约 2 秒可退出捕获。'
    : keyboardLockPending ? '请允许浏览器键盘捕获；若没有权限提示，可直接使用 Esc 等快捷键按钮。'
    : '浏览器可能占用实体 Esc；可点击工具条 Esc。实体捕获可使用本机入口或 HTTPS。';
}
function unlockKeyboard() {
  keyboardGeneration++;
  keyboardLocked = false;
  try { navigator.keyboard?.unlock?.(); } catch {}
  keyboardNote();
}
async function lockKeyboard() {
  keyboardNote();
  if (!controlling || document.fullscreenElement !== stage || keyboardLocked || keyboardLockPending ||
      !window.isSecureContext || typeof navigator.keyboard?.lock !== 'function') return;
  keyboardLockPending = true;
  keyboardNote();
  const generation = keyboardGeneration;
  try {
    // Keyboard Lock keeps browser shortcuts available to the remote computer.
    // The browser's long-Esc escape gesture always remains available.
    await navigator.keyboard.lock();
    if (generation !== keyboardGeneration || !controlling || document.fullscreenElement !== stage) {
      navigator.keyboard.unlock();
      return;
    }
    keyboardLocked = true;
  } catch {
    if (generation === keyboardGeneration) toast('未启用实体键盘捕获，可使用全屏快捷键按钮');
  } finally {
    keyboardLockPending = false;
    keyboardNote();
    if (generation !== keyboardGeneration && controlling && document.fullscreenElement === stage) void lockKeyboard();
  }
}
function setControl(active) {
  const previous = controlling;
  controlling = active;
  stage.classList.toggle('controlling', active);
  $('control').firstChild.textContent = active ? '释放控制 ' : '接管控制 ';
  $('fs-control').textContent = active ? '释放控制' : '接管控制';
  $('fs-state').textContent = active ? '正在控制' : '观看模式';
  document.querySelectorAll('[data-shortcut],#release-keys,#fs-reset').forEach(b => b.disabled = !active);
  $('hint').textContent = active ? '已接管。点击画面输入；切换窗口将释放控制。'
    : '当前为观看模式，点击「接管控制」或进入全屏开始操作。';
  if (!active) {
    buttons = 0; pending = null; heldKeys.clear();
    if (previous || keyboardLocked || keyboardLockPending) unlockKeyboard();
    if (document.pointerLockElement === stage) document.exitPointerLock();
  } else if (!previous) {
    stage.focus({preventScroll: true});
    void lockKeyboard();
  }
  keyboardNote();
}
function release() {
  pending = null; buttons = 0; heldKeys.clear();
  send({type: 'release'});
  setControl(false);
}
function toggleControl() {
  if (controlling) release();
  else if (!send({type: 'acquire'})) toast('控制连接尚未就绪，请稍后重试');
}
function connect() {
  clearTimeout(reconnect);
  ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
  ws.onopen = () => { $('connection').innerHTML = '<i class="dot good"></i>控制连接已就绪'; };
  ws.onmessage = event => {
    let data; try { data = JSON.parse(event.data); } catch { return; }
    if (data.type === 'state') setControl(data.hid.controlling);
    else if (data.type === 'error') toast(data.message);
  };
  ws.onclose = () => {
    setControl(false);
    $('connection').innerHTML = '<i class="dot"></i>控制连接已断开';
    reconnect = setTimeout(connect, 2000);
  };
}
$('control').onclick = toggleControl;
$('fs-control').onclick = toggleControl;
setInterval(() => send({type: 'heartbeat'}), 1000);
setInterval(() => { if (pending && controlling) { send(pending); pending = null; } }, 20);

function fromToolbar(event) { return Boolean(event.target?.closest?.('.fullscreen-controls,.fullscreen-edge')); }
const fullscreenControls = $('fullscreen-controls');
fullscreenControls.addEventListener('mouseleave', () => {
  fullscreenControls.classList.remove('toolbar-revealed');
  fullscreenControls.querySelectorAll('details').forEach(menu => menu.open = false);
  if (fullscreenControls.contains(document.activeElement)) stage.focus({preventScroll: true});
});
fullscreenControls.addEventListener('focusout', event => {
  if (!fullscreenControls.contains(event.relatedTarget)) fullscreenControls.classList.remove('toolbar-revealed');
});
function position(event) {
  const r = screen.getBoundingClientRect();
  const sourceRatio = (screen.naturalWidth || 16) / (screen.naturalHeight || 9);
  let width = r.width, height = r.height, left = r.left, top = r.top;
  if (width / height > sourceRatio) { width = height * sourceRatio; left += (r.width - width) / 2; }
  else { height = width / sourceRatio; top += (r.height - height) / 2; }
  return {x: Math.max(0, Math.min(1, (event.clientX - left) / width)),
          y: Math.max(0, Math.min(1, (event.clientY - top) / height))};
}
function mouse(event, wheel = 0) {
  if (!controlling || fromToolbar(event)) return;
  const mode = $('mouse-mode').value;
  if (mode === 'relative') {
    if (document.pointerLockElement !== stage && !wheel) return;
    const dx = Math.max(-500, Math.min(500, Math.round(event.movementX || 0)));
    const dy = Math.max(-500, Math.min(500, Math.round(event.movementY || 0)));
    const previous = pending?.mode === 'relative' ? pending : null;
    pending = {type: 'mouse', mode, buttons, dx: Math.max(-500, Math.min(500, dx + (previous?.dx || 0))),
               dy: Math.max(-500, Math.min(500, dy + (previous?.dy || 0))), wheel};
  } else pending = {type: 'mouse', mode, buttons, ...position(event), wheel};
  if (wheel || event.type !== 'mousemove') { send(pending); pending = null; }
}
stage.addEventListener('mousemove', event => mouse(event));
stage.addEventListener('mousedown', event => {
  if (!controlling || fromToolbar(event)) return;
  event.preventDefault(); stage.focus({preventScroll: true});
  if ($('mouse-mode').value === 'relative' && document.pointerLockElement !== stage) {
    try { stage.requestPointerLock()?.catch(() => toast('鼠标锁定需要浏览器许可')); }
    catch { toast('当前浏览器不支持鼠标锁定'); }
    return;
  }
  buttons = event.buttons; mouse(event);
});
window.addEventListener('mouseup', event => {
  if (!controlling || !buttons) return;
  buttons = event.buttons;
  if (fromToolbar(event)) resetInputs(); else mouse(event);
});
stage.addEventListener('wheel', event => {
  if (!controlling || fromToolbar(event)) return;
  event.preventDefault(); mouse(event, event.deltaY > 0 ? -1 : 1);
}, {passive: false});
stage.addEventListener('contextmenu', event => { if (controlling && !fromToolbar(event)) event.preventDefault(); });
for (const type of ['keydown', 'keyup']) window.addEventListener(type, event => {
  const down = type === 'keydown';
  // This local chord exposes the toolbar even when relative mouse capture is active.
  if (down && !event.isComposing && document.fullscreenElement === stage &&
      event.code === 'Space' && event.ctrlKey && event.altKey && !event.shiftKey && !event.metaKey) {
    event.preventDefault();
    if (!event.repeat) {
      resetInputs();
      if (document.pointerLockElement === stage) document.exitPointerLock();
      fullscreenControls.classList.add('toolbar-revealed');
      $('fs-control').focus({preventScroll: true});
    }
    return;
  }
  if (!controlling || event.isComposing) return;
  // Key-up is also sent if focus moved after key-down; resetInputs clears stale holds.
  if (document.activeElement !== stage && (down || !heldKeys.has(event.code))) return;
  event.preventDefault();
  if (down && event.repeat) return;
  if (down) heldKeys.add(event.code); else heldKeys.delete(event.code);
  // Escape is forwarded even while pointer lock is active.
  send({type: 'key', code: event.code, down});
}, {capture: true});
window.addEventListener('blur', release);
stage.addEventListener('blur', resetInputs);
window.addEventListener('pagehide', () => { release(); ws?.close(); });
document.addEventListener('visibilitychange', () => { if (document.hidden) release(); });
document.addEventListener('pointerlockchange', () => {
  if (document.pointerLockElement !== stage) resetInputs();
});
document.addEventListener('fullscreenchange', () => {
  if (document.fullscreenElement === stage) {
    stage.focus({preventScroll: true});
    if (!controlling && !send({type: 'acquire'})) toast('控制连接未就绪，可在全屏工具条重试接管');
    void lockKeyboard();
  } else {
    fullscreenControls.classList.remove('toolbar-revealed');
    unlockKeyboard(); resetInputs();
    if (document.pointerLockElement === stage) document.exitPointerLock();
  }
});
$('mouse-mode').onchange = () => { resetInputs(); if (document.pointerLockElement) document.exitPointerLock(); };
for (const id of ['release-keys', 'fs-reset']) $(id).onclick = () => { resetInputs(); stage.focus(); };
document.querySelectorAll('[data-shortcut]').forEach(button => {
  button.addEventListener('mousedown', event => event.preventDefault());
  button.onclick = () => {
    if (!controlling) return;
    send({type: 'shortcut', name: button.dataset.shortcut});
    stage.focus();
  };
});
$('fullscreen').onclick = async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await stage.requestFullscreen({keyboardLock: 'browser'});
    stage.focus();
  } catch { toast('当前浏览器无法进入全屏'); }
};
$('fs-exit').onclick = async () => {
  try { await document.exitFullscreen(); stage.focus(); } catch { toast('退出全屏失败'); }
};
$('fs-keyboard').onclick = () => { stage.focus(); void lockKeyboard(); };
$('logout').onclick = async () => { release(); await fetch('/api/logout', {method: 'POST'}); location.href = '/login'; };
async function settings() {
  try {
    const response = await fetch('/api/video', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({width: Number($('width').value), fps: Number($('target-fps').value), quality: Number($('quality').value)})});
    if (!response.ok) throw new Error(await response.text());
  } catch (error) { toast(error.message); }
}
for (const id of ['width', 'target-fps', 'quality']) $(id).onchange = settings;
function startStream() { screen.src = '/stream.mjpg?t=' + Date.now(); streamStarted = true; }
screen.onerror = () => { streamStarted = false; screen.hidden = true; };
async function status() {
  try {
    const response = await fetch('/api/status');
    if (response.status === 401) { location.href = '/login'; return; }
    if (!response.ok) throw new Error('状态读取失败');
    const {video: v, hid: h} = await response.json();
    $('signal').textContent = v.signal ? 'HDMI 已连接' : '暂无 HDMI 信号';
    $('signal-dot').classList.toggle('good', v.signal);
    $('hdmi-status').textContent = v.signal ? '正常' : '无信号';
    $('hdmi-status').classList.toggle('good', v.signal);
    $('usb-status').textContent = h.connected ? '已连接' : '未连接';
    $('usb-status').classList.toggle('good', h.connected);
    $('source').textContent = v.source_width ? `${v.source_width} × ${v.source_height} / ${v.source_hz} Hz` : 'HDMI IN';
    $('size').textContent = v.width ? `${v.width} × ${v.height}` : '—';
    $('fps').textContent = v.signal ? `${v.fps} fps` : '—';
    $('bandwidth').textContent = v.signal ? `MJPEG · 约 ${(v.jpeg_bytes * v.fps * 8 / 1e6).toFixed(1)} Mbps` : '等待 HDMI 信号';
    $('empty').hidden = v.signal; screen.hidden = !v.signal;
    $('video-error').textContent = v.error || '检查 HDMI 连接及信号源';
    if (v.width && v.height) stage.style.setProperty('--ratio', `${v.width}/${v.height}`);
    if (v.signal && !streamStarted) startStream();
    if (!v.signal && streamStarted) { screen.removeAttribute('src'); streamStarted = false; }
    $('width').value = String([960, 1280, 1920].includes(v.width) ? v.width : 1280);
    $('target-fps').value = String(v.target_fps); $('quality').value = String(v.quality);
  } catch { $('connection').innerHTML = '<i class="dot"></i>正在重连'; }
  finally { setTimeout(status, 2000); }
}
setControl(false); connect(); status();
