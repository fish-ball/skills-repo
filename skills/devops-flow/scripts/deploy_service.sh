#!/usr/bin/env bash
# Deploy the optional devops-flow console as a resident service.
#
#   scripts/deploy_service.sh --name my-devops --title "DevOps 管理台" \
#       --description "需求、计划、UAT、缺陷与追溯" [--python /path/to/python]
#
# Registers the service with the platform when it does not exist yet, syncs the
# console from the skill, writes .service/env and the hooks, restarts, probes
# /api/health. Run it from the project's code repository after `devopsctl init`.
#
# Options:
#   --name NAME          service alias (required; also the APP_DIR name)
#   --title TEXT         required when registering a new service
#   --description TEXT   required when registering a new service
#   --data-root PATH     override the data root (default: `devopsctl where`)
#   --python PATH        interpreter with fastapi + uvicorn + pyyaml
#                        (default: a venv managed inside APP_DIR)
#   --app-dir PATH       default /data/app/apps/NAME
#   --no-register        fail instead of registering a missing service
#   --no-start           sync only; do not start / restart / probe
set -euo pipefail

SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CLI="$SKILL_DIR/scripts/devopsctl.py"
SERVICE_SRC="$SKILL_DIR/assets/service"
PLATFORM="${DEVOPS_PLATFORM_URL:-http://127.0.0.1:8080}"
APPS_ROOT="${DEVOPS_APPS_ROOT:-/data/app/apps}"
WORKSPACE_ROOT="${WORKSPACE:-/workspace}"

name=""; title=""; description=""; data_root=""; python=""; app_dir=""
do_register=1; do_start=1
while [ $# -gt 0 ]; do
  case "$1" in
    --name) name="${2:?--name 需要值}"; shift 2 ;;
    --title) title="${2:?--title 需要值}"; shift 2 ;;
    --description) description="${2:?--description 需要值}"; shift 2 ;;
    --data-root) data_root="${2:?--data-root 需要值}"; shift 2 ;;
    --python) python="${2:?--python 需要值}"; shift 2 ;;
    --app-dir) app_dir="${2:?--app-dir 需要值}"; shift 2 ;;
    --no-register) do_register=0; shift ;;
    --no-start) do_start=0; shift ;;
    -h|--help) sed -n '2,26p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done
[ -n "$name" ] || { echo "--name 必填" >&2; exit 2; }
app_dir="${app_dir:-$APPS_ROOT/$name}"

json_get() { python3 -c 'import json,sys; print(json.load(sys.stdin).get(sys.argv[1]) or "")' "$1"; }

# ------------------------------------------------------------------- roots
where_json="$(DEVOPS_DATA_ROOT="$data_root" python3 "$CLI" where --json)" || {
  echo "devopsctl where 失败：先在代码仓库里运行 devopsctl init" >&2
  exit 1
}
code_root="$(printf '%s' "$where_json" | json_get code_root)"
data_root="$(printf '%s' "$where_json" | json_get data_root)"
[ -n "$code_root" ] && [ -n "$data_root" ] || {
  echo "未配置数据根：先运行 devopsctl init --project <key> --data-root <path>" >&2
  exit 1
}

# Paths under the workspace are stored relative to it, so the deployed copy
# keeps working when the service is restored into another instance.
rel_or_abs() {
  case "$1" in
    "$WORKSPACE_ROOT"/*) printf '%s' "${1#"$WORKSPACE_ROOT"/}" ;;
    *) printf '%s' "$1" ;;
  esac
}

# ------------------------------------------------------------------ python
if [ -n "$python" ]; then
  case "$python" in /*) ;; *) python="$(cd "$(dirname "$python")" && pwd)/$(basename "$python")" ;; esac
  [ -x "$python" ] || { echo "解释器不可用: $python" >&2; exit 1; }
else
  python="$app_dir/.venv/bin/python"
  if [ ! -x "$python" ]; then
    echo "==> 在 $app_dir/.venv 创建解释器"
    python3 -m venv "$app_dir/.venv"
  fi
fi
if ! "$python" -c "import fastapi, uvicorn, yaml" >/dev/null 2>&1; then
  if [ -z "${python##"$app_dir"/.venv/*}" ]; then
    echo "==> 安装 fastapi uvicorn pyyaml"
    "$python" -m pip install -q fastapi uvicorn pyyaml
  else
    echo "解释器缺少 fastapi / uvicorn / pyyaml: $python" >&2
    exit 1
  fi
fi

# ---------------------------------------------------------------- register
services_json="$(curl -sS --max-time 10 "$PLATFORM/services")"
exists="$(printf '%s' "$services_json" | python3 -c '
import json, sys
name = sys.argv[1]
print("1" if any(s.get("name") == name for s in json.load(sys.stdin).get("services", [])) else "0")
' "$name")"
if [ "$exists" = "0" ]; then
  [ "$do_register" = "1" ] || { echo "服务 $name 尚未登记（--no-register）" >&2; exit 1; }
  [ -n "$title" ] && [ -n "$description" ] || {
    echo "服务 $name 尚未登记：登记需要 --title 与 --description" >&2
    exit 2
  }
  echo "==> 登记服务 $name"
  body="$(python3 -c '
import json, sys
name, title, description, app_dir = sys.argv[1:5]
print(json.dumps({
    "name": name,
    "title": title,
    "description": description,
    "kind": "http",
    "command": "bash .service/start.sh $PORT",
    "cwd": app_dir,
    "env": {"PYTHONUNBUFFERED": "1"},
    "auto_start": True,
    "restart": "on-failure",
    "access_mode": "private",
    "start": False,
}, ensure_ascii=False))
' "$name" "$title" "$description" "$app_dir")"
  curl -sS --fail -X POST "$PLATFORM/services" -H 'Content-Type: application/json' -d "$body" >/dev/null
fi

# -------------------------------------------------------------------- sync
echo "==> 同步管理台到 $app_dir"
mkdir -p "$app_dir/.service" "$app_dir/app" "$app_dir/static"
rm -rf "$app_dir/app" "$app_dir/static"
cp -a "$SERVICE_SRC/app" "$app_dir/app"
cp -a "$SERVICE_SRC/static" "$app_dir/static"
find "$app_dir/app" "$app_dir/static" -name __pycache__ -type d -prune -exec rm -rf {} +
cp "$SERVICE_SRC/start.sh" "$app_dir/.service/start.sh"

cat > "$app_dir/.service/env" <<EOF
# Written by scripts/deploy_service.sh. Relative paths resolve against \$WORKSPACE.
DEVOPSCTL="$(rel_or_abs "$CLI")"
DEVOPS_CODE_ROOT="$(rel_or_abs "$code_root")"
DEVOPS_DATA_ROOT="$data_root"
DEVOPS_PYTHON="$(rel_or_abs "$python")"
DEVOPS_SERVICE_NAME="$name"
EOF

cat > "$app_dir/.service/resolve.sh" <<'HOOK'
#!/usr/bin/env bash
# Sourced by start.sh and the hooks: loads .service/env and resolves
# workspace-relative paths against $WORKSPACE.
set -euo pipefail
: "${APP_DIR:?APP_DIR is required}"
WORKSPACE_ROOT="${WORKSPACE:-/workspace}"
_env_file="$APP_DIR/.service/env"
test -f "$_env_file" || { echo "missing $_env_file (run scripts/deploy_service.sh)" >&2; exit 1; }
set -a
. "$_env_file"
set +a
_resolve() { case "$1" in /*) printf '%s' "$1" ;; *) printf '%s/%s' "$WORKSPACE_ROOT" "$1" ;; esac; }
DEVOPSCTL="$(_resolve "${DEVOPSCTL:?DEVOPSCTL is required in .service/env}")"
DEVOPS_PYTHON="$(_resolve "${DEVOPS_PYTHON:?DEVOPS_PYTHON is required in .service/env}")"
DEVOPS_CODE_ROOT="$(_resolve "${DEVOPS_CODE_ROOT:-$WORKSPACE_ROOT}")"
: "${DEVOPS_DATA_ROOT:?DEVOPS_DATA_ROOT is required in .service/env}"
export DEVOPSCTL DEVOPS_PYTHON DEVOPS_CODE_ROOT DEVOPS_DATA_ROOT
HOOK

cat > "$app_dir/.service/install-check" <<'HOOK'
#!/usr/bin/env bash
set -euo pipefail
: "${APP_DIR:?APP_DIR is required}"
. "$APP_DIR/.service/resolve.sh"
test -f "$DEVOPSCTL" || { echo "missing devopsctl: $DEVOPSCTL" >&2; exit 1; }
test -x "$DEVOPS_PYTHON" || { echo "missing python: $DEVOPS_PYTHON" >&2; exit 1; }
"$DEVOPS_PYTHON" -c "import fastapi, uvicorn, yaml" || exit 1
test -d "$DEVOPS_DATA_ROOT" || { echo "missing data root: $DEVOPS_DATA_ROOT" >&2; exit 1; }
test -f "$APP_DIR/app/main.py" || { echo "missing service code: $APP_DIR/app/main.py" >&2; exit 1; }
exit 0
HOOK

cat > "$app_dir/.service/archive" <<'HOOK'
#!/usr/bin/env bash
# Pack the data root into the service archive so console and data travel together.
#
# The snapshot goes inside the app tree (app/.service/devops-data): the platform
# restores that tree before running the restore hook, and it restores only the
# extra/ trees it discovered itself. Its own copy drops .git, so the history
# travels as a git bundle next to a plain tar of the working tree.
set -euo pipefail
: "${APP_DIR:?APP_DIR is required}"
: "${ARCHIVE_STAGING:?ARCHIVE_STAGING is required}"
. "$APP_DIR/.service/resolve.sh"
dest="$ARCHIVE_STAGING/app/.service/devops-data"
rm -rf "$dest"
mkdir -p "$dest"
"$DEVOPS_PYTHON" "$DEVOPSCTL" lock-run -- bash -c '
  set -euo pipefail
  tar -C "$DEVOPS_DATA_ROOT" --exclude=./.git --exclude=./generated --exclude=./.lock \
      --exclude="*/__pycache__" -cf "$1/data.tar" .
  if [ -d "$DEVOPS_DATA_ROOT/.git" ]; then
    git -C "$DEVOPS_DATA_ROOT" bundle create -q "$1/data.bundle" --all
  fi
' _ "$dest"
HOOK

cat > "$app_dir/.service/restore" <<'HOOK'
#!/usr/bin/env bash
# Restore the archived data root only when this instance has none.
# Live data is never overwritten by an older snapshot.
set -euo pipefail
: "${APP_DIR:?APP_DIR is required}"
. "$APP_DIR/.service/resolve.sh"
src="${RESTORE_ROOT:-$APP_DIR}/.service/devops-data"
if [ ! -d "$src" ]; then
  echo "归档里没有数据根快照，跳过"
  exit 0
fi
if [ -d "$DEVOPS_DATA_ROOT" ] && [ -n "$(ls -A "$DEVOPS_DATA_ROOT")" ]; then
  echo "数据根已存在且非空，保留现有数据: $DEVOPS_DATA_ROOT"
elif [ -f "$src/data.bundle" ]; then
  mkdir -p "$DEVOPS_DATA_ROOT"
  git clone -q "$src/data.bundle" "$DEVOPS_DATA_ROOT"
  echo "已从归档恢复数据根（含 Git 历史）: $DEVOPS_DATA_ROOT"
elif [ -f "$src/data.tar" ]; then
  mkdir -p "$DEVOPS_DATA_ROOT"
  tar -C "$DEVOPS_DATA_ROOT" -xf "$src/data.tar"
  echo "已从归档恢复数据根: $DEVOPS_DATA_ROOT"
else
  echo "数据根快照为空，跳过"
fi
rm -rf "$src"
HOOK

cat > "$app_dir/.service/cleanup" <<'HOOK'
#!/usr/bin/env bash
set -euo pipefail
exit 0
HOOK

cat > "$app_dir/.service/deps.json" <<'JSON'
{
  "apt": [],
  "notes": "Console code is in APP_DIR; data stays in DEVOPS_DATA_ROOT and is packed by the archive hook."
}
JSON

chmod +x "$app_dir/.service/start.sh" "$app_dir/.service/install-check" \
  "$app_dir/.service/archive" "$app_dir/.service/restore" "$app_dir/.service/cleanup"
python3 "$CLI" stamp > "$app_dir/.service/skill-stamp"

# ----------------------------------------------------------- restart + probe
if [ "$do_start" = "1" ]; then
  info="$(curl -sS --max-time 10 "$PLATFORM/services/$name")"
  status="$(printf '%s' "$info" | json_get status)"
  port="$(printf '%s' "$info" | json_get port)"
  if [ "$status" = "running" ]; then
    curl -sS --fail -X POST "$PLATFORM/services/$name/restart" >/dev/null
  else
    curl -sS --fail -X POST "$PLATFORM/services/$name/start" >/dev/null
  fi
  echo "==> 等待 $name (port $port) 健康"
  healthy=0
  for _ in $(seq 1 30); do
    if curl -sS --max-time 2 "http://127.0.0.1:$port/api/health" 2>/dev/null | python3 -c '
import json, sys
data = json.load(sys.stdin)
sys.exit(0 if data.get("ok") else 1)
' 2>/dev/null; then
      healthy=1
      break
    fi
    sleep 1
  done
  if [ "$healthy" != "1" ]; then
    echo "健康检查未通过: curl http://127.0.0.1:$port/api/health" >&2
    exit 1
  fi
  curl -sS "http://127.0.0.1:$port/api/health" | python3 -c '
import json, sys
data = json.load(sys.stdin)["data"]
print("健康: data_root=%s stale=%s" % (data.get("data_root"), data.get("stale")))
'
fi
echo "已部署 $name -> $app_dir"
