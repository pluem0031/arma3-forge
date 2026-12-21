#!/usr/bin/env bash
# Run Arma Forge in this terminal (Ctrl+C to stop). Needs Python 3.12+.
# The addresses to open and (on first run) the one-time setup code are printed at start.
# Console-only fallback for the owner login: ./setup-password.sh
cd "$(dirname "$0")" || exit 1
exec "${PYTHON:-python3}" -m armaforge
