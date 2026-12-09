#!/usr/bin/with-contenv bash
# shellcheck shell=bash
set -e
echo "[stock_tracker] Start"
exec python3 -m stocktracker --options /data/options.json --data /data
