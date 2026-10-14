import errno
import json
import math
import os
import select
import struct
import threading
import time
from pathlib import Path

KEYS = {f'Key{chr(65+i)}': 4+i for i in range(26)}
KEYS.update({f'Digit{i}': 29+i for i in range(1, 10)})
KEYS.update(Digit0=39, Enter=40, Escape=41, Backspace=42, Tab=43, Space=44,
            Minus=45, Equal=46, BracketLeft=47, BracketRight=48, Backslash=49,
            Semicolon=51, Quote=52, Backquote=53, Comma=54, Period=55, Slash=56,
            CapsLock=57, PrintScreen=70, ScrollLock=71, Pause=72, Insert=73, Home=74,
            PageUp=75, Delete=76, End=77, PageDown=78, ArrowRight=79, ArrowLeft=80,
            ArrowDown=81, ArrowUp=82, NumLock=83, NumpadDivide=84, NumpadMultiply=85,
            NumpadSubtract=86, NumpadAdd=87, NumpadEnter=88, Numpad0=98, NumpadDecimal=99,
            IntlBackslash=100)
KEYS.update({f'F{i}': 57+i for i in range(1, 13)})
KEYS.update({f'Numpad{i}': 88+i for i in range(1, 10)})
MODIFIERS = dict(ControlLeft=1, ShiftLeft=2, AltLeft=4, MetaLeft=8,
                 ControlRight=16, ShiftRight=32, AltRight=64, MetaRight=128)
SHORTCUTS = {'ctrl-alt-del': ['ControlLeft', 'AltLeft', 'Delete'],
             'alt-tab': ['AltLeft', 'Tab'], 'win': ['MetaLeft'],
             'f12': ['F12'], 'ctrl-esc': ['ControlLeft', 'Escape'],
             'ctrl-shift-esc': ['ControlLeft', 'ShiftLeft', 'Escape'],
             'esc': ['Escape'], 'tab': ['Tab'], 'enter': ['Enter'],
             'backspace': ['Backspace'], 'delete': ['Delete'],
             'print-screen': ['PrintScreen'], 'pause': ['Pause'],
             'arrow-up': ['ArrowUp'], 'arrow-down': ['ArrowDown'],
             'arrow-left': ['ArrowLeft'], 'arrow-right': ['ArrowRight']}
SHORTCUTS.update({f'f{i}': [f'F{i}'] for i in range(1, 13)})


def keyboard_report(pressed):
    modifier = 0
    keys = []
    for code in sorted(pressed):
        modifier |= MODIFIERS.get(code, 0)
        if code in KEYS:
            keys.append(KEYS[code])
    if len(keys) > 6:
        keys = [1] * 6  # HID ErrorRollOver; modifiers still work.
    return bytes([modifier, 0] + keys + [0] * (6 - len(keys)))


def absolute_report(buttons, x, y, wheel=0):
    return struct.pack('<BHHb', buttons, round(x * 32767), round(y * 32767), wheel)


def relative_reports(buttons, dx, dy, wheel=0):
    while dx or dy or wheel:
        x, y, w = (max(-127, min(127, n)) for n in (dx, dy, wheel))
        yield struct.pack('<Bbbb', buttons, x, y, w)
        dx, dy, wheel = dx-x, dy-y, wheel-w
    if not (dx or dy or wheel):
        return


class HID:
    def __init__(self, mapping='/run/nanopc-ipkvm-gadget/hid.json'):
        self.mapping = Path(mapping)
        self.lock = threading.RLock()
        self.fds = {}
        self.paths = {}
        self.owner = None
        self.last_seen = 0
        self.pressed = set()
        self.buttons = 0
        self.position = (0.5, 0.5)
        self.error = ''
        self.needs_reset = True

    def _write(self, name, report):
        try:
            if not self.paths:
                self.paths = json.loads(self.mapping.read_text())
            if name not in self.fds:
                self.fds[name] = os.open(self.paths[name], os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
            fd = self.fds[name]
            deadline = time.monotonic() + 0.12
            while True:
                try:
                    if os.write(fd, report) != len(report):
                        raise OSError('USB HID 短写入')
                    self.error = ''
                    return
                except BlockingIOError:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError('USB HID 未响应；请检查 OTG 数据线')
                    select.select([], [fd], [], remaining)
        except Exception as exc:
            self.error = str(exc)
            self.needs_reset = True
            self.owner = None
            self.pressed.clear()
            self.buttons = 0
            self._close_fds()
            self.paths = {}
            raise OSError(self.error) from exc

    def _close_fds(self):
        for fd in self.fds.values():
            os.close(fd)
        self.fds.clear()

    def _neutral(self):
        self.pressed.clear()
        self.buttons = 0
        self._write('keyboard', bytes(8))
        self._write('relative', bytes(4))
        self._write('absolute', absolute_report(0, *self.position))
        self.needs_reset = False

    def acquire(self, token):
        with self.lock:
            if self.owner not in (None, token):
                return False
            self._neutral()
            self.owner, self.last_seen = token, time.monotonic()
            return True

    def heartbeat(self, token):
        with self.lock:
            if self.owner == token:
                self.last_seen = time.monotonic()

    def release(self, token=None):
        with self.lock:
            if token is not None and self.owner != token:
                return
            self.owner = None  # Invalidate even if the disconnected USB cannot be released now.
            try:
                self._neutral()
            except OSError:
                pass

    def watchdog(self):
        with self.lock:
            if self.owner and (time.monotonic() - self.last_seen > 5 or not self.status()['connected']):
                self.release()
            if self.needs_reset and not self.owner:
                try:
                    self._neutral()
                except OSError:
                    pass

    def status(self, token=None):
        with self.lock:
            try:
                udc = Path('/sys/class/udc/fc000000.usb/state').read_text().strip()
            except OSError:
                udc = 'unknown'
            return dict(connected=udc == 'configured', state=udc, error=self.error,
                        occupied=self.owner is not None, controlling=bool(token and self.owner == token))

    def action(self, token, data):
        with self.lock:
            if self.owner != token:
                raise PermissionError('请先接管控制')
            self.last_seen = time.monotonic()
            kind = data.get('type')
            if kind == 'key':
                code, down = data.get('code'), data.get('down')
                if code not in KEYS and code not in MODIFIERS or type(down) is not bool:
                    raise ValueError('无效按键')
                if down:
                    self.pressed.add(code)
                else:
                    self.pressed.discard(code)
                self._write('keyboard', keyboard_report(self.pressed))
            elif kind == 'mouse':
                buttons = data.get('buttons', 0)
                wheel = data.get('wheel', 0)
                if type(buttons) is not int or not 0 <= buttons <= 31 or type(wheel) is not int or not -8 <= wheel <= 8:
                    raise ValueError('无效鼠标数据')
                if data.get('mode') == 'absolute':
                    x, y = data.get('x'), data.get('y')
                    if any(type(n) not in (int, float) or not math.isfinite(n) or not 0 <= n <= 1 for n in (x, y)):
                        raise ValueError('无效坐标')
                    self.position = (x, y)
                    self._write('absolute', absolute_report(buttons, x, y, wheel))
                elif data.get('mode') == 'relative':
                    dx, dy = data.get('dx', 0), data.get('dy', 0)
                    if any(type(n) is not int or abs(n) > 500 for n in (dx, dy)):
                        raise ValueError('无效移动距离')
                    reports = list(relative_reports(buttons, dx, dy, wheel))
                    for report in reports or [struct.pack('<Bbbb', buttons, 0, 0, 0)]:
                        self._write('relative', report)
                else:
                    raise ValueError('无效鼠标模式')
                self.buttons = buttons
            elif kind == 'reset':
                self._neutral()
            elif kind == 'shortcut':
                name = data.get('name')
                if name not in SHORTCUTS:
                    raise ValueError('无效组合键')
                self._write('keyboard', keyboard_report(SHORTCUTS[name]))
                try:
                    time.sleep(0.04)
                finally:
                    self._write('keyboard', keyboard_report(self.pressed))
            else:
                raise ValueError('未知控制消息')

    def close(self):
        with self.lock:
            self.release()
            self._close_fds()
