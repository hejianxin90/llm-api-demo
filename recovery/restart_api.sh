#!/bin/bash
set -euo pipefail

PROJECT_DIR="$HOME/github_repo/llm-api-demo"

case "${1:-}" in
  llm-api-1|llm-api-2|llm-api-3)
    SERVICE="$1"
    ;;
  *)
    echo "拒绝操作：不允许重启该服务" >&2
    exit 2
    ;;
esac

cd "$PROJECT_DIR"

exec docker compose restart "$SERVICE"
