#!/bin/sh
set -eu

: "${PROMETHEUS_MULTIPROC_DIR:=/tmp/prometheus_multiproc}"
export PROMETHEUS_MULTIPROC_DIR

mkdir -p "$PROMETHEUS_MULTIPROC_DIR"

# 只由 Gunicorn Master 启动前清理一次，不能放在 Worker 启动逻辑中。
find "$PROMETHEUS_MULTIPROC_DIR" -maxdepth 1 -type f -delete

exec "$@"
