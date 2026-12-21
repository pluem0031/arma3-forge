#!/usr/bin/env bash
# Create or replace the admin username/password (everyone logged in is signed out).
cd "$(dirname "$0")" || exit 1
exec "${PYTHON:-python3}" -m fasterweb --set-password
