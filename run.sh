#!/usr/bin/env bash
# ============================================================
# Text-to-CAD Agent · 一键运行脚本(幂等, 可重复执行)
#
#   ./run.sh          启动全部服务(LiteLLM 代理 + 后端)
#   ./run.sh stop     停止全部服务
#   ./run.sh status   查看状态
#
# 首次使用: cp .env.example .env && 编辑 .env 填好上游模型与密钥
# 全部环境变量说明见 DEPLOY.md
# ============================================================
set -euo pipefail
cd "$(dirname "$0")"

# ---- 加载 .env（不覆盖已在 shell 里显式导出的变量）----
if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
  echo "[env] 已加载 .env"
fi

PORT="${T2C_PORT:-30080}"
export T2C_ENGINE="${T2C_ENGINE:-claude}"
export T2C_MASTER_KEY="${T2C_MASTER_KEY:-sk-local}"
LITELLM_PORT="${T2C_LITELLM_PORT:-40061}"
LOG_DIR=logs
mkdir -p "$LOG_DIR"

# ---- 上游配置自检：缺了就直说，不要等到用户点了生成才 401 ----
if [ -z "${T2C_UPSTREAM_BASE_URL:-}" ] || [ -z "${T2C_UPSTREAM_API_KEY:-}" ] \
   || [ -z "${T2C_UPSTREAM_MODEL:-}" ]; then
  cat >&2 <<'MISSING'
[config] ✗ 缺少上游 LLM 配置。请执行:

    cp .env.example .env
    # 然后编辑 .env, 至少填这三项:
    #   T2C_UPSTREAM_BASE_URL=https://api.openai.com/v1
    #   T2C_UPSTREAM_API_KEY=sk-...
    #   T2C_UPSTREAM_MODEL=gpt-4o

详见 DEPLOY.md「环境变量」一节。
MISSING
  exit 1
fi

port_pid() { ss -tlnp 2>/dev/null | grep ":$1 " | grep -oP 'pid=\K[0-9]+' | head -1 || true; }

kill_port() {
  local pid; pid=$(port_pid "$1")
  if [ -n "${pid:-}" ]; then kill "$pid" 2>/dev/null && echo "[stop] 已停止端口 $1 (pid $pid)"; sleep 1; fi
}

if [ "${1:-}" = "stop" ]; then
  kill_port "$PORT"; kill_port "$LITELLM_PORT"; exit 0
fi
if [ "${1:-}" = "status" ]; then
  for p in "$LITELLM_PORT" "$PORT"; do
    if [ -n "$(port_pid "$p")" ]; then echo "端口 $p: 运行中 (pid $(port_pid "$p"))"; else echo "端口 $p: 未运行"; fi
  done
  exit 0
fi

echo "======== Text-to-CAD 一键启动 ========"
echo "[engine] LLM 引擎: $T2C_ENGINE (T2C_ENGINE=codex|claude 可切换)"

# ---- 0. 可选: 为私有网关补一条 hosts 解析 ----
# 只在显式设置 T2C_HOSTS_ENTRY="<IP> <域名>" 时才写, 默认什么都不做。
if [ -n "${T2C_HOSTS_ENTRY:-}" ]; then
  host_name="${T2C_HOSTS_ENTRY##* }"
  if ! grep -q "$host_name" /etc/hosts 2>/dev/null; then
    if [ -w /etc/hosts ]; then
      echo "$T2C_HOSTS_ENTRY" >> /etc/hosts
      echo "[hosts] 已写入: $T2C_HOSTS_ENTRY"
    else
      echo "[hosts] ⚠ 无权写 /etc/hosts, 请手动执行:"
      echo "        sudo sh -c 'echo \"$T2C_HOSTS_ENTRY\" >> /etc/hosts'"
    fi
  fi
fi

# ---- 1. Python 虚拟环境 ----
if [ ! -x .venv/bin/python ]; then
  PY=""
  for cand in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$cand" >/dev/null 2>&1; then PY=$(command -v "$cand"); break; fi
  done
  [ -n "$PY" ] || { echo "[venv] ✗ 未找到 python3.10+"; exit 1; }
  echo "[venv] 用 $PY 创建虚拟环境..."
  "$PY" -m venv .venv
fi
echo "[deps] 安装/校验依赖(已装则秒过)..."
# 不要在每次部署启动时无条件执行 pip。simplecadapi 的构建依赖解析可能耗时很久，
# 这期间 30080 尚未监听，外部反向代理会持续返回 502。
deps_ready() {
  ./.venv/bin/python -c \
    'import fastapi, uvicorn, pydantic, simplecadapi, trimesh, jsonschema, litellm, rich' \
    >/dev/null 2>&1
}

if [ "${T2C_INSTALL_DEPS:-0}" = "1" ] || ! deps_ready; then
  echo "[deps] 环境不完整，开始安装依赖（最长等待 ${T2C_PIP_TIMEOUT:-600} 秒）..."
  timeout "${T2C_PIP_TIMEOUT:-600}" ./.venv/bin/pip install -r requirements.txt \
    || { echo "[deps] ✗ 安装失败或超时；可查看上方 pip 输出后重试"; exit 1; }
  deps_ready || { echo "[deps] ✗ 安装结束，但关键模块仍无法导入"; exit 1; }
else
  echo "[deps] ✓ 现有虚拟环境可用，跳过 pip install"
fi

# ---- 2. Codex Responses API 本地代理 ----
if ! curl -s -o /dev/null -m 2 "http://localhost:$LITELLM_PORT/health/liveliness"; then
  kill_port "$LITELLM_PORT"
  echo "[litellm] 启动 :$LITELLM_PORT ..."
  DEBUG=0 nohup ./.venv/bin/litellm --config litellm_config.yaml --port "$LITELLM_PORT" \
    > "$LOG_DIR/litellm.log" 2>&1 &
  for _ in $(seq 1 40); do
    curl -s -o /dev/null -m 2 "http://localhost:$LITELLM_PORT/health/liveliness" && break
    sleep 1
  done
  curl -s -o /dev/null -m 2 "http://localhost:$LITELLM_PORT/health/liveliness" \
    || { echo "[litellm] ✗ 启动失败, 见 $LOG_DIR/litellm.log"; exit 1; }
fi
echo "[litellm] ✓ :$LITELLM_PORT"

# ---- 3. 后端(FastAPI + Codex CLI + 静态页 + /explainer) ----
kill_port "$PORT"
echo "[server] 启动 :$PORT ..."
# 日志按主机名分文件: 项目在共享卷上, 多台机器(开发机+部署 pod)同时跑服务时
# 写同一个 server.log 会互相污染, 排障时极具误导性(踩过)
SERVER_LOG="$LOG_DIR/server-$(hostname).log"
T2C_PORT="$PORT" nohup ./.venv/bin/python server/app.py > "$SERVER_LOG" 2>&1 &
for _ in $(seq 1 20); do
  curl -s -o /dev/null -m 2 "http://localhost:$PORT/" && break
  sleep 1
done

# ---- 4. 自检 ----
# /explainer/ 只在讲解页构建产物存在时才检查: app.py:387 的挂载本身就是条件式的,
# 无条件检查会让没有该目录的部署直接判定启动失败。
CHECK_URLS="/"
[ -d architecture-explainer/dist ] && CHECK_URLS="$CHECK_URLS /explainer/"
ok=1
for u in $CHECK_URLS; do
  code=$(curl -s -o /dev/null -w "%{http_code}" -m 5 "http://localhost:$PORT$u" || echo 000)
  if [ "$code" = "200" ]; then echo "[check] ✓ GET $u -> 200"; else echo "[check] ✗ GET $u -> $code"; ok=0; fi
done
[ "$ok" = "1" ] || { echo "启动异常, 见 $SERVER_LOG"; exit 1; }

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
cat <<TIP

======== 启动完成 ✓ ========
本机访问: http://localhost:$PORT/
局域网:   http://${IP:-<本机IP>}:$PORT/
引擎:     $T2C_ENGINE  (上游 $T2C_UPSTREAM_MODEL @ $T2C_UPSTREAM_BASE_URL)

日志: tail -f $SERVER_LOG $LOG_DIR/litellm.log
停止: ./run.sh stop

挂在反向代理子路径下也可以, 前端已做自适配(结尾带不带 / 均可), 见 DEPLOY.md。
TIP
