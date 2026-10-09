#!/usr/bin/python3
"""Privileged, standalone boot helper. Installed root-owned outside user source."""
import grp
import json
import os
import subprocess
import time
from pathlib import Path

ROOT = Path('/sys/kernel/config/usb_gadget')
GADGET = ROOT / 'g1'
RUNTIME = Path('/run/nanopc-ipkvm-gadget')
KEYBOARD = bytes.fromhex('05010906a101050719e029e71500250175019508810295017508810395057501050819012905910295017503910395067508150025650507190029658100c0')
RELATIVE = bytes.fromhex('05010902a1010901a1000509190129051500250195057501810295017503810105010930093109381581257f750895038106c0c0')
ABSOLUTE = bytes.fromhex('05010902a1010901a1000509190129051500250195057501810295017503810305010930093116000026ff7f75109502810209381581257f750895018106c0c0')
FUNCTIONS = [('hid.0', 'keyboard', 1, 1, 8, KEYBOARD),
             ('hid.1', 'relative', 2, 1, 4, RELATIVE),
             ('hid.2', 'absolute', 0, 0, 6, ABSOLUTE)]


def write(path, value):
    # configfs requires a write syscall; an empty Python write does not unbind UDC.
    path.write_bytes(value if isinstance(value, bytes) else (str(value) + '\n').encode())


def backup():
    folder = Path('/var/lib/nanopc-ipkvm/original-gadget')
    if folder.exists():
        return
    folder.mkdir(parents=True, mode=0o700)
    result = {}
    if GADGET.exists():
        for path in GADGET.rglob('*'):
            if path.is_symlink():
                result[str(path.relative_to(GADGET))] = {'symlink': os.readlink(path)}
            elif path.is_file():
                try:
                    result[str(path.relative_to(GADGET))] = {'hex': path.read_bytes().hex()}
                except OSError:
                    pass
    (folder / 'config.json').write_text(json.dumps(result, indent=2))
    print('Original gadget saved:', folder)


def prepare():
    subprocess.run(['modprobe', 'libcomposite'], check=True)
    subprocess.run(['modprobe', 'usb_f_hid'], check=True)
    if not ROOT.exists():
        subprocess.run(['mount', '-t', 'configfs', 'none', '/sys/kernel/config'], check=True)
    backup()
    GADGET.mkdir(exist_ok=True)
    conf = GADGET / 'configs/c.1'
    conf.mkdir(exist_ok=True)
    missing = False
    for function, _, protocol, subclass, length, desc in FUNCTIONS:
        path = GADGET / 'functions' / function
        if path.exists():
            if path.joinpath('report_desc').read_bytes() != desc or int(path.joinpath('report_length').read_text()) != length:
                raise RuntimeError(f'{function} has a different descriptor; existing gadget preserved')
        else:
            missing = True
        missing |= not (conf / function).is_symlink()
    previous = (GADGET / 'UDC').read_text().strip()
    for other in ROOT.iterdir():
        if other != GADGET and other.joinpath('UDC').read_text().strip():
            raise RuntimeError('Another USB gadget is already bound; refusing to replace it')
    if missing and previous:
        write(GADGET / 'UDC', '')
        time.sleep(0.2)
    try:
        if not (GADGET / 'idVendor').read_text().strip() or int((GADGET / 'idVendor').read_text(), 0) == 0:
            for name, value in [('idVendor', '0x0525'), ('idProduct', '0xa4ac'), ('bcdUSB', '0x0200'), ('bcdDevice', '0x0101')]:
                write(GADGET / name, value)
        strings = GADGET / 'strings/0x409'
        strings.mkdir(exist_ok=True)
        for name, value in [('serialnumber', 'NanoPC-T6-IPKVM'), ('manufacturer', 'NanoPC'), ('product', 'IPKVM Keyboard and Mouse')]:
            if not (strings / name).read_text().strip():
                write(strings / name, value)
        for function, _, protocol, subclass, length, desc in FUNCTIONS:
            path = GADGET / 'functions' / function
            if not path.exists():
                path.mkdir()
                for name, value in [('protocol', protocol), ('subclass', subclass), ('report_length', length), ('report_desc', desc)]:
                    write(path / name, value)
            if not (conf / function).is_symlink():
                (conf / function).symlink_to(path)
        if not (GADGET / 'UDC').read_text().strip():
            udc = 'fc000000.usb'
            if not Path('/sys/class/udc', udc).exists():
                raise RuntimeError('USB OTG controller is unavailable')
            write(GADGET / 'UDC', udc)
    except Exception:
        # If adding the new interface fails, keep the pre-existing keyboard/mouse usable.
        if previous and not (GADGET / 'UDC').read_text().strip():
            link = conf / 'hid.2'
            if link.is_symlink():
                link.unlink()
            write(GADGET / 'UDC', previous)
        raise
    gid = grp.getgrnam('ipkvm').gr_gid
    mapping = {}
    for function, name, *_ in FUNCTIONS:
        major_minor = (GADGET / 'functions' / function / 'dev').read_text().strip()
        uevent = Path('/sys/dev/char', major_minor, 'uevent')
        for _ in range(30):
            if uevent.exists():
                break
            time.sleep(0.1)
        values = dict(line.split('=', 1) for line in uevent.read_text().splitlines() if '=' in line)
        path = Path('/dev') / values['DEVNAME']
        for _ in range(30):
            if path.exists():
                break
            time.sleep(0.1)
        os.chown(path, 0, gid)
        os.chmod(path, 0o660)
        mapping[name] = str(path)
    RUNTIME.mkdir(exist_ok=True)
    temporary = RUNTIME / 'hid.json.tmp'
    temporary.write_text(json.dumps(mapping))
    os.chmod(temporary, 0o644)
    temporary.replace(RUNTIME / 'hid.json')
    print('USB HID ready:', json.dumps(mapping))


def edid():
    desired = Path('/etc/nanopc-ipkvm/1080p_multi_hz.edid')
    if not desired.exists():
        return
    data = desired.read_bytes()
    if len(data) != 256 or data[:8] != bytes.fromhex('00ffffffffffff00') or data[126] != 1 or any(sum(data[i:i+128]) % 256 for i in (0, 128)):
        raise RuntimeError('Invalid EDID')
    current = RUNTIME / 'current.edid'
    result = subprocess.run(['v4l2-ctl', '-d', '/dev/video20', f'--get-edid=file={current},format=raw'], capture_output=True)
    if result.returncode == 0 and current.exists() and current.read_bytes() == data:
        print('HDMI EDID unchanged')
        return
    backup_path = Path('/var/lib/nanopc-ipkvm/original.edid')
    if result.returncode == 0 and current.exists() and not backup_path.exists():
        backup_path.write_bytes(current.read_bytes())
    subprocess.run(['v4l2-ctl', '-d', '/dev/video20', f'--set-edid=file={desired},format=raw'], check=True)
    subprocess.run(['v4l2-ctl', '-d', '/dev/video20', f'--get-edid=file={current},format=raw'], check=True)
    if current.read_bytes() != data:
        raise RuntimeError('EDID read-back mismatch')
    print('HDMI EDID applied')


if __name__ == '__main__':
    prepare()
    edid()
