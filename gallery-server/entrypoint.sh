#!/bin/sh
# Starts as root only to make /data usable by uid 10001, then drops to that user.
set -e

DATA_DIR="${DATA_DIR:-/data}"
PORT="${PORT:-8080}"
# Only these addresses (comma-separated, CIDRs allowed) may set X-Forwarded-* headers.
TRUSTED_PROXY_IPS="${TRUSTED_PROXY_IPS:-127.0.0.1}"

if [ "$(id -u)" = "0" ]; then
    mkdir -p "$DATA_DIR/photos/.incoming"
    chown 10001:10001 "$DATA_DIR" "$DATA_DIR/photos" "$DATA_DIR/photos/.incoming"
    # An existing database from an earlier run (e.g. restored by root) must stay writable.
    for f in "$DATA_DIR"/galleries.sqlite3*; do
        [ -e "$f" ] && chown 10001:10001 "$f"
    done
    exec setpriv --reuid=10001 --regid=10001 --init-groups \
        uvicorn gallery_server.app:app --host 0.0.0.0 --port "$PORT" \
        --proxy-headers --forwarded-allow-ips "$TRUSTED_PROXY_IPS"
fi

mkdir -p "$DATA_DIR/photos/.incoming"
exec uvicorn gallery_server.app:app --host 0.0.0.0 --port "$PORT" \
    --proxy-headers --forwarded-allow-ips "$TRUSTED_PROXY_IPS"
