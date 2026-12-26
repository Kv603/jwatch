#!/bin/sh
# Local Python setup for Linux, run as the service account.
set -eu
cd "$(dirname "$0")"
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
mkdir -p data
if [ ! -e config.yaml ]; then
    (umask 077 && cp config.yml.dist config.yaml)
fi
printf '%s\n' 'Edit config.yaml, then run .venv/bin/python monitor.py'
