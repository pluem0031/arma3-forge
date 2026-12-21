#!/usr/bin/env bash
# Linux equivalent of install-autostart.ps1: a systemd service that starts Arma Forge
# at boot (no login needed) and restarts it 10 s after it stops.
# Runs as the user who calls this script (via sudo), so data/ and the Arma server files stay theirs.
#   sudo ./install-systemd.sh            install + start
#   sudo ./install-systemd.sh --remove   stop + uninstall
# Logs:  journalctl -u arma-forge -f
set -euo pipefail
NAME=arma-forge
UNIT=/etc/systemd/system/$NAME.service

if [ "$(id -u)" -ne 0 ]; then
  echo "Run with sudo: sudo $0 $*" >&2
  exit 1
fi

if [ "${1:-}" = "--remove" ]; then
  systemctl disable --now "$NAME" 2>/dev/null || true
  rm -f "$UNIT"
  systemctl daemon-reload
  echo "Removed $NAME."
  exit 0
fi

DIR="$(cd "$(dirname "$0")" && pwd)"
RUN_USER="${SUDO_USER:-}"
if [ -z "$RUN_USER" ] || [ "$RUN_USER" = "root" ]; then
  echo "Call this with sudo from the normal account that should run the panel (not as root)." >&2
  exit 1
fi
PYTHON="${PYTHON:-$(command -v python3)}"
if ! "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
  echo "Python 3.12 or newer is required ($PYTHON is $("$PYTHON" -V 2>&1))." >&2
  exit 1
fi

cat > "$UNIT" <<EOF
[Unit]
Description=Arma Forge (Arma 3 server panel) on http://localhost:8090
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$RUN_USER
WorkingDirectory=$DIR
ExecStart=$PYTHON -m armaforge
Restart=always
RestartSec=10
Environment=PYTHONUNBUFFERED=1
# Arma servers started from the panel are its child processes; keep them running when the
# panel restarts (stop them from the panel instead).
KillMode=process

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now "$NAME"
sleep 4
systemctl --no-pager --lines=5 status "$NAME" || true
if command -v curl >/dev/null && curl -fsS -o /dev/null http://127.0.0.1:8090/; then
  echo "Arma Forge answers on http://localhost:8090"
else
  echo "Not answering yet - check: journalctl -u $NAME -e"
fi
