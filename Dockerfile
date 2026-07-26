# ============================================================
# Text-to-CAD Agent
#
# 系统库清单不是猜的：cadquery-ocp 的 wheel 已用 auditwheel 把 OCCT 全家桶
# 打包进 cadquery_ocp.libs/，真正需要系统提供的只有下面这几个（对
# OCP.cpython-*.so 跑 ldd 得出）。少装 libgl1 的表现是 import cadquery 时
# 报 "libGL.so.1: cannot open shared object file"。
# ============================================================
FROM python:3.13-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        libgl1 \
        libx11-6 \
        libxcb1 \
        libexpat1 \
        curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 先只拷依赖清单，让 pip 层能被缓存（simplecadapi/OCP 的安装很慢）
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# 运行时数据挂卷；容器内不写仓库目录
RUN mkdir -p workspace logs
VOLUME ["/app/workspace"]

EXPOSE 30080

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD curl -fsS http://localhost:30080/ || exit 1

CMD ["python", "server/app.py"]
