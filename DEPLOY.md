# 部署指南

- [1. 本地开发](#1-本地开发)
- [2. Docker](#2-docker)
- [3. 服务器常驻](#3-服务器常驻)
- [4. 反向代理 / 子路径](#4-反向代理--子路径)
- [5. 环境变量全表](#5-环境变量全表)
- [6. 排障](#6-排障)

---

## 1. 本地开发

**前置条件**：Python 3.10+（推荐 3.13）、Linux 或 macOS、一个 OpenAI 兼容的
LLM 端点。Windows 请用 WSL2——`run.sh` 是 bash 脚本，且几个测试依赖 POSIX 进程组。

```bash
cp .env.example .env
$EDITOR .env                 # 至少填 T2C_UPSTREAM_{BASE_URL,API_KEY,MODEL}
./run.sh
```

`run.sh` 做四件事，每步都幂等，随时可以重复执行：

1. 加载 `.env`，校验上游三项配置是否齐全（缺了直接报错退出，不会让你点了生成才发现）
2. 没有 `.venv/` 就创建，并检测依赖是否可导入——**已装则跳过 pip**
3. 起 LiteLLM 代理（默认 :40061），轮询 `/health/liveliness` 直到就绪
4. 起 FastAPI（默认 :30080），自检 `GET /` 返回 200

```bash
./run.sh status    # 看两个端口的状态
./run.sh stop      # 停止
tail -f logs/server-$(hostname).log logs/litellm.log
```

> 首次安装依赖要 3~10 分钟——`cadquery-ocp` 的 wheel 有几百 MB。
> `run.sh` 之所以先探测再决定装不装，就是因为无条件 pip 会让 :30080
> 迟迟不监听，前面挂着反向代理的话会一直返回 502。

### 系统依赖

`cadquery-ocp` 的 wheel 自带了整套 OCCT，但仍需要系统提供几个基础库：

```bash
# Debian / Ubuntu
sudo apt-get install -y libgl1 libx11-6 libxcb1 libexpat1

# RHEL / Fedora
sudo dnf install -y mesa-libGL libX11 libxcb expat
```

缺了的典型症状是 `import cadquery` 时报
`libGL.so.1: cannot open shared object file`。

### 出站网络

除了你配置的 LLM 上游，运行时还有一个**可选**的出站目标：标准件库
`api.step.parts`（`cadkit.load_part()` 用，缓存在 `.cache/step-parts/`）。
拿不到时会自动降级成参数化占位几何并记一条 assumption，**不会导致生成失败**。
完全不想联网就设 `T2C_STDPARTS=0`。

前端资源（Three.js 等）已全部内置在 `static/vendor/`，页面本身不依赖任何 CDN。

---

## 2. Docker

```bash
cp .env.example .env
$EDITOR .env
docker compose up -d --build
```

打开 http://localhost:30080/ 。生成的模型与会话数据挂在宿主机 `./workspace`，
容器重建不丢。

> ⚠️ **本仓库的 Dockerfile 与 compose 文件尚未在本机做过完整构建验证**（开发环境
> 里没有 docker）。系统库清单是对 `OCP.cpython-*.so` 跑 `ldd` 得出的实测结果，
> 但镜像构建、依赖解析和跨服务网络请自行验证一遍。遇到问题欢迎提 issue。

```bash
docker compose logs -f app        # 后端日志
docker compose logs -f litellm    # 代理日志
docker compose down               # 停止
docker compose up -d --build app  # 只重建后端
```

镜像里没有 Claude Code CLI，所以 compose 直接把 `T2C_ENGINE` 设成 `codex`，
省掉首轮的降级探测（见第 6 节）。

---

## 3. 服务器常驻

`run.sh` 用 `nohup` 起后台进程，能活过 SSH 断开，但**活不过重启**。要真正常驻用
systemd：

```ini
# /etc/systemd/system/text-to-cad.service
[Unit]
Description=Text-to-CAD Agent
After=network-online.target
Wants=network-online.target

[Service]
Type=forking
User=t2c
WorkingDirectory=/opt/text-to-cad-agent
ExecStart=/opt/text-to-cad-agent/run.sh
ExecStop=/opt/text-to-cad-agent/run.sh stop
Restart=on-failure
RestartSec=10
# 生成的代码在本机执行，务必用独立低权限用户，别用 root
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now text-to-cad
sudo journalctl -u text-to-cad -f
```

### 磁盘

`workspace/` 会持续增长——每个模型的 STL 可达 20 MB，一次装配件生成会同时留下
`model.stl`、`parts/*.stl` 和 `.last_good/` 快照。开发期实测半个月攒到近 1 GB。
生产环境建议加个清理任务：

```bash
# 删掉 30 天前未再访问的会话目录
find workspace -maxdepth 1 -type d -mtime +30 -exec rm -rf {} +
```

---

## 4. 反向代理 / 子路径

前端已做子路径自适配（用相对路径请求 API），挂在 `/anything/` 下也能工作，
URL 结尾带不带 `/` 都可以。

Nginx 示例：

```nginx
location /cad/ {
    proxy_pass http://127.0.0.1:30080/;
    proxy_http_version 1.1;

    # 下面四行是必须的：生成进度是 SSE 长连接，
    # 默认缓冲会让直播面板一直空白直到整轮结束。
    proxy_buffering off;
    proxy_cache off;
    proxy_set_header Connection '';
    chunked_transfer_encoding off;

    # 单次建模可能跑十几分钟，默认 60s 会把连接掐断
    proxy_read_timeout 1800s;
    proxy_send_timeout 1800s;

    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

`client_max_body_size` 也要放宽到 10M 以上——图片输入的请求体上限是 8 MB。

---

## 5. 环境变量全表

### 上游 LLM（必填）

| 变量 | 默认 | 说明 |
|---|---|---|
| `T2C_UPSTREAM_BASE_URL` | — | 上游 `/v1` 地址 |
| `T2C_UPSTREAM_API_KEY` | — | 上游密钥 |
| `T2C_UPSTREAM_MODEL` | — | 上游真实模型名 |
| `T2C_MASTER_KEY` | `sk-local` | 本地 LiteLLM 代理自己的 key，仅回环使用 |

### 服务

| 变量 | 默认 | 说明 |
|---|---|---|
| `T2C_PORT` | `30080` | Web 服务端口 |
| `T2C_LITELLM_PORT` | `40061` | 本地代理端口 |
| `T2C_INSTALL_DEPS` | `0` | 设 `1` 强制重装依赖 |
| `T2C_PIP_TIMEOUT` | `600` | 依赖安装超时（秒） |
| `T2C_HOSTS_ENTRY` | 空 | 形如 `"10.0.0.1 llm.internal"`，非空才写 `/etc/hosts` |

### 引擎

| 变量 | 默认 | 说明 |
|---|---|---|
| `T2C_ENGINE` | `claude` | `claude` \| `codex`。没装 Claude CLI 时会自动降级到 `codex` |
| `T2C_MODEL` | `t2c-model` | 对应 `litellm_config.yaml` 里的别名 |
| `T2C_BASE_URL` | `http://localhost:40061/v1` | 后端实际请求的地址 |
| `T2C_API_KEY` | 回落到 `T2C_MASTER_KEY` | |
| `T2C_CODEX_TIMEOUT` | `600` | 单次调用超时（秒） |
| `T2C_CLAUDE_BIN` | `claude` | Claude Code CLI 路径 |
| `T2C_CLAUDE_MODEL` | `claude-opus-4-8` | |
| `T2C_CLAUDE_TIMEOUT` | `1800` | 大型可动件光思考就要 10 分钟以上 |
| `T2C_CLAUDE_EFFORT` | 空（= CLI 默认 high） | 设 `medium` 可把单轮压到约一半耗时 |

### 生成行为

| 变量 | 默认 | 说明 |
|---|---|---|
| `T2C_MAX_REPAIR` | `3` | 静态件校验失败后的重试次数 |
| `T2C_MAX_REPAIR_ARTICULATED` | `5` | 可动件（成功率低，给更多预算） |
| `T2C_ALLOW_FINISHING` | `1` | 设 `0` 关掉圆角/倒角/抽壳，退回"积木"行为 |
| `T2C_STDPARTS` | `1` | 设 `0` 让标准件全走参数化占位 |

---

## 6. 排障

### 启动即报 `[config] ✗ 缺少上游 LLM 配置`

`.env` 没建或三项没填全。注意 `run.sh` 只在**当前目录**找 `.env`。

### 生成一直失败，日志里是 502 Bad Gateway

网关对**非流式**请求有固定超时（常见 60~90 秒），而推理型模型思考一次就要 80 秒
以上。`codex_api.py` 已全程走 SSE，如果你换了自建代理，确认它**没有把流式响应缓冲
成整块**再转发——LiteLLM 默认是透传的，但某些 Nginx 配置会缓冲（见第 4 节）。

### 前端直播面板长时间空白

正常现象。推理型模型生成大型可动件时会先思考 5~8 分钟一个字不吐。已加 15 秒心跳
（`· 仍在推理…`），看到心跳就说明还活着。真卡死的表现是**连心跳都停了**。

### 日志里出现 `Claude CLI 启动失败`，然后一切正常

预期行为。`T2C_ENGINE` 默认是 `claude`，本机没装 Claude Code CLI 时 `llm.py` 会捕获
这个错误并**永久降级**到 codex 引擎，之后不再重试。想消掉这行日志就显式设
`T2C_ENGINE=codex`。

### `import cadquery` 报 `libGL.so.1: cannot open shared object file`

缺系统库，见第 1 节的 apt/dnf 命令。

### 可动件（带关节的 URDF）成功率很低

已知局限，不是配置问题。实测 56 次生成里可动件最终成功率只有 27%、且没有一次
一次过，平均要 4.3 轮。静态单体是 91%。调大 `T2C_MAX_REPAIR_ARTICULATED` 能提高
通过率但更慢更贵。这是本项目最需要改进的地方。

### 端口被占用

```bash
./run.sh stop                    # 优先用这个
ss -tlnp | grep -E ':(30080|40061)'   # 还占着就看是谁
```

### 磁盘被 workspace 撑满

见第 3 节的清理命令。也可以直接 `rm -rf workspace/<session_id>`——每个会话目录
是自包含的，删掉只丢那次的历史记录，不影响服务。
