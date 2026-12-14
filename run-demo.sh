#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 077
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
export TUNNEL_CONFIG=demo.toml
exec .venv/bin/python -m uvicorn console.app:create_app --factory --host 127.0.0.1 --port 3000
