#!/usr/bin/python3
import argparse
import getpass
import hashlib
import json
import secrets
from pathlib import Path

parser = argparse.ArgumentParser(description='Set IPKVM web password (sudo required)')
parser.add_argument('--initial', action='store_true')
args = parser.parse_args()
path = Path('/etc/nanopc-ipkvm/config.json')
if args.initial:
    if path.exists():
        raise SystemExit('Config already exists')
    password = secrets.token_urlsafe(12)
    config = dict(username='pi', host='0.0.0.0', port=8090, video_device='/dev/video20')
else:
    config = json.loads(path.read_text())
    password = getpass.getpass('New IPKVM password: ')
    if len(password) < 4 or password != getpass.getpass('Repeat password: '):
        raise SystemExit('Password must match and have at least 4 characters')
salt = secrets.token_bytes(16)
config.update(password_salt=salt.hex(), password_hash=hashlib.pbkdf2_hmac('sha256', password.encode(), salt, 310000).hex())
path.write_text(json.dumps(config, indent=2) + '\n')
path.chmod(0o640)
if args.initial:
    print('WEB_USERNAME=pi')
    print('WEB_PASSWORD=' + password)
else:
    print('Password updated. Restart nanopc-ipkvm.service to invalidate old sessions.')
