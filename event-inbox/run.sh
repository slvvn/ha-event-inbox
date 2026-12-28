#!/usr/bin/env bash
set -euo pipefail

mkdir -p /data
export DATA_DIR=/data
export PYTHONUNBUFFERED=1

if [ -f /data/options.json ]; then
  eval "$(python3 - <<'PY'
import json, shlex

try:
    with open("/data/options.json", encoding="utf-8") as fh:
        opts = json.load(fh)
except Exception:
    opts = {}

print("export RETENTION_DAYS=" + shlex.quote(str(opts.get("retention_days", 90))))
print("export WEBHOOK_HOST=" + shlex.quote(str(opts.get("webhook_host") or "")))
PY
)"
fi

export RETENTION_DAYS="${RETENTION_DAYS:-90}"
export WEBHOOK_HOST="${WEBHOOK_HOST:-}"
export UI_PORT="${UI_PORT:-8098}"
export HOOK_PORT="${HOOK_PORT:-8099}"
export MCP_PORT="${MCP_PORT:-8100}"

cd /app
exec python3 -m app.main
