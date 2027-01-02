#!/usr/bin/env bash
set -euo pipefail

mkdir -p /data
export DATA_DIR=/data
export PYTHONUNBUFFERED=1

if [ -f /data/options.json ]; then
  eval "$(python3 - <<'PY'
import json, os, shlex

try:
    with open("/data/options.json", encoding="utf-8") as fh:
        opts = json.load(fh)
except Exception:
    opts = {}

if "retention_days" in opts and not os.environ.get("RETENTION_DAYS"):
    print("export RETENTION_DAYS=" + shlex.quote(str(opts["retention_days"])))
print("export WEBHOOK_HOST=" + shlex.quote(str(opts.get("webhook_host") or "")))
PY
)"
fi

export WEBHOOK_HOST="${WEBHOOK_HOST:-}"
export UI_PORT="${UI_PORT:-8098}"
export HOOK_PORT="${HOOK_PORT:-8099}"
export MCP_PORT="${MCP_PORT:-8100}"

cd /app
exec python3 -m app.main
