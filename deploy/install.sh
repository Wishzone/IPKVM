#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
test "$(id -u)" = 0 || { echo 'Run with sudo'; exit 1; }
test -s build/libcapture.so
getent group ipkvm >/dev/null || groupadd --system ipkvm
id ipkvm >/dev/null 2>&1 || useradd --system --gid ipkvm --groups video --home-dir /var/lib/nanopc-ipkvm --shell /usr/sbin/nologin ipkvm
install -d -m 0750 -o root -g ipkvm /etc/nanopc-ipkvm
install -d -m 0700 -o root -g root /var/lib/nanopc-ipkvm
install -m 0755 -o root -g root deploy/gadget.py /usr/local/sbin/nanopc-ipkvm-gadget
install -m 0644 deploy/99-nanopc-ipkvm.rules /etc/udev/rules.d/
install -m 0644 deploy/nanopc-ipkvm.service /etc/systemd/system/
install -m 0644 deploy/nanopc-ipkvm-gadget.service /etc/systemd/system/
if [ -f assets/1080p_multi_hz.edid ]; then
    install -m 0644 assets/1080p_multi_hz.edid /etc/nanopc-ipkvm/
fi
if [ ! -f /etc/nanopc-ipkvm/config.json ]; then
    /usr/bin/python3 deploy/password.py --initial
fi
chown root:ipkvm /etc/nanopc-ipkvm/config.json
chmod 0640 /etc/nanopc-ipkvm/config.json
udevadm control --reload-rules
systemctl daemon-reload
systemctl enable --now nanopc-ipkvm-gadget.service nanopc-ipkvm.service
systemctl is-active nanopc-ipkvm.service
