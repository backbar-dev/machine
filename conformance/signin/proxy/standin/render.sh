#!/usr/bin/env bash
# Writes the stand-in proxy configuration for a fixture into a directory that
# Caddy mounts as /etc/caddy. Usage: render.sh FIXTURE OUTDIR
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$2/rendered"
cp "$here/Caddyfile" "$here/snippets.caddy" "$2/"
python3 -I "$here/render.py" "$1" "$2/rendered"
