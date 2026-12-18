#!/usr/bin/env bash
# Resident launcher for the devops-flow console.
# The platform injects APP_DIR / PORT / WORKSPACE; everything else comes from
# .service/env, written by scripts/deploy_service.sh.
set -euo pipefail

: "${APP_DIR:?APP_DIR is required}"
: "${PORT:?PORT is required}"
port="${1:-$PORT}"

. "$APP_DIR/.service/resolve.sh"

test -f "$DEVOPSCTL" || { echo "missing devopsctl: $DEVOPSCTL" >&2; exit 1; }
test -x "$DEVOPS_PYTHON" || { echo "missing python: $DEVOPS_PYTHON" >&2; exit 1; }
test -d "$DEVOPS_DATA_ROOT" || { echo "missing data root: $DEVOPS_DATA_ROOT" >&2; exit 1; }
test -f "$APP_DIR/app/main.py" || { echo "missing service code: $APP_DIR/app/main.py" >&2; exit 1; }

export PYTHONUNBUFFERED=1
cd "$APP_DIR"
exec "$DEVOPS_PYTHON" -m uvicorn app.main:app --host 0.0.0.0 --port "$port"
