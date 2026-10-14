import math
import struct
import unittest
from unittest.mock import patch

from ipkvm.hid import HID, absolute_report, keyboard_report, relative_reports


class MemoryHID(HID):
    def __init__(self):
        super().__init__()
        self.reports = []
        self.fail = False

    def _write(self, name, report):
        if self.fail:
            self.needs_reset = True
            raise OSError('USB disconnected')
        self.reports.append((name, report))

    def status(self, token=None):
        return dict(connected=True, occupied=self.owner is not None, controlling=bool(token and self.owner == token))


class ReportTests(unittest.TestCase):
    def test_keyboard_modifiers_and_rollover(self):
        self.assertEqual(keyboard_report({'ControlLeft', 'AltRight', 'KeyA'}), bytes([65, 0, 4, 0, 0, 0, 0, 0]))
        self.assertEqual(keyboard_report({f'Key{x}' for x in 'ABCDEFG'})[2:], bytes([1]*6))
        self.assertEqual(keyboard_report(set()), bytes(8))

    def test_absolute_and_split_relative(self):
        self.assertEqual(absolute_report(3, 0, 1, -1), struct.pack('<BHHb', 3, 0, 32767, -1))
        reports = list(relative_reports(2, 300, -290, -3))
        decoded = [struct.unpack('<Bbbb', r) for r in reports]
        self.assertEqual(sum(r[1] for r in decoded), 300)
        self.assertEqual(sum(r[2] for r in decoded), -290)
        self.assertEqual(sum(r[3] for r in decoded), -3)
        self.assertTrue(all(r[0] == 2 for r in decoded))

    def test_owner_and_lost_lease_release(self):
        h = MemoryHID()
        self.assertTrue(h.acquire('a'))
        self.assertFalse(h.acquire('b'))
        h.action('a', dict(type='key', code='KeyW', down=True))
        h.action('a', dict(type='mouse', mode='relative', buttons=1, dx=0, dy=0))
        h.last_seen -= 6
        h.watchdog()
        self.assertIsNone(h.owner)
        self.assertEqual(h.pressed, set())
        self.assertEqual(h.buttons, 0)
        with self.assertRaises(PermissionError):
            h.action('a', dict(type='key', code='KeyW', down=True))
        self.assertTrue(h.acquire('b'))
        h.release('a')
        self.assertEqual(h.owner, 'b')

    def test_failure_invalidates_owner_and_releases_on_recovery(self):
        h = MemoryHID()
        h.acquire('a')
        h.action('a', dict(type='key', code='KeyA', down=True))
        h.fail = True
        h.release('a')
        self.assertIsNone(h.owner)
        self.assertTrue(h.needs_reset)
        h.fail = False
        h.watchdog()
        self.assertFalse(h.needs_reset)
        self.assertIn(('keyboard', bytes(8)), h.reports[-3:])

    def test_usb_disconnect_revokes_controller(self):
        h = MemoryHID()
        h.acquire('a')
        h.action('a', dict(type='key', code='KeyW', down=True))
        with patch.object(h, 'status', return_value={'connected': False}):
            h.watchdog()
        self.assertIsNone(h.owner)
        self.assertEqual(h.pressed, set())

    def test_invalid_input_and_shortcuts(self):
        h = MemoryHID()
        h.acquire('a')
        for data in [dict(type='key', code='KeyA', down='yes'),
                     dict(type='mouse', mode='absolute', x=math.nan, y=0),
                     dict(type='mouse', mode='absolute', x=2, y=0),
                     dict(type='mouse', mode='relative', dx=501, dy=0),
                     dict(type='mouse', mode='relative', dx=0, dy=0, buttons=32)]:
            with self.assertRaises(ValueError):
                h.action('a', data)
        with patch('ipkvm.hid.time.sleep'):
            h.action('a', dict(type='shortcut', name='ctrl-alt-del'))
        self.assertEqual(h.reports[-2], ('keyboard', keyboard_report({'ControlLeft', 'AltLeft', 'Delete'})))
        self.assertEqual(h.reports[-1], ('keyboard', bytes(8)))

    def test_device_write_failure_revokes_live_controller(self):
        h = HID()
        h.paths = {'keyboard': '/dev/hidg0'}
        h.owner = 'controller'
        h.pressed.add('KeyA')
        h.buttons = 1
        with patch('ipkvm.hid.os.open', return_value=100), patch('ipkvm.hid.os.close'), \
             patch('ipkvm.hid.os.write', side_effect=OSError('device disconnected')):
            with self.assertRaises(OSError):
                h.action('controller', dict(type='key', code='KeyW', down=True))
        self.assertIsNone(h.owner)
        self.assertEqual(h.pressed, set())
        self.assertEqual(h.buttons, 0)
        self.assertTrue(h.needs_reset)

    def test_virtual_reserved_keys_and_modifier_restoration(self):
        h = MemoryHID()
        h.acquire('a')
        h.action('a', dict(type='key', code='ShiftLeft', down=True))
        for name, codes in [('esc', ['Escape']), ('tab', ['Tab']), ('f5', ['F5']),
                            ('ctrl-shift-esc', ['ControlLeft', 'ShiftLeft', 'Escape'])]:
            with patch('ipkvm.hid.time.sleep'):
                h.action('a', dict(type='shortcut', name=name))
            self.assertEqual(h.reports[-2], ('keyboard', keyboard_report(codes)))
            self.assertEqual(h.reports[-1], ('keyboard', keyboard_report({'ShiftLeft'})))
        self.assertEqual(keyboard_report({'Escape'})[2], 41)

    def test_nonblocking_report_retry(self):
        h = HID()
        h.paths = {'keyboard': '/dev/hidg0'}
        with patch('ipkvm.hid.os.open', return_value=100), \
             patch('ipkvm.hid.os.write', side_effect=[BlockingIOError(), 8]) as write, \
             patch('ipkvm.hid.select.select') as wait:
            h._write('keyboard', bytes(8))
        self.assertEqual(write.call_count, 2)
        wait.assert_called_once()


if __name__ == '__main__':
    unittest.main()
