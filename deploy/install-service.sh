#!/bin/sh
# Explicitly run as root on the destination Linux server, after copying to /opt/ambil.
set -eu
if [ "$(id -u)" -ne 0 ]; then
  echo "Jalankan sudo sh /opt/ambil/deploy/install-service.sh" >&2
  exit 1
fi
if [ ! -x /opt/ambil/mulai.sh ]; then
  echo "Ekstrak paket Linux ke /opt/ambil terlebih dahulu." >&2
  exit 1
fi
if ! id ambil >/dev/null 2>&1; then
  useradd --system --home-dir /var/lib/ambil --shell /usr/sbin/nologin ambil
fi
install -d -m 700 -o ambil -g ambil /var/lib/ambil /var/lib/ambil/data /var/lib/ambil/downloads
install -m 644 /opt/ambil/deploy/ambil.service /etc/systemd/system/ambil.service
systemctl daemon-reload
systemctl enable --now ambil.service
systemctl --no-pager status ambil.service
