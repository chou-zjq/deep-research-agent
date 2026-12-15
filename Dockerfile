# syntax=docker/dockerfile:1
# ============================================================================
# Deep Research Agent — backend 镜像（多阶段构建）
#
# 设计要点：
# 1. 两阶段：builder 装依赖到 venv，runtime 只拷 venv + 代码 → 镜像小
# 2. 非 root 用户运行（§8 L11 要求）
# 3. SQLite 落在 /data volume，重启容器数据仍在
# 4. HEALTHCHECK 打 /health，容器编排能感知存活
# 5. 只容器化 backend（§8 L11「不做前端容器化」）
# ============================================================================

# ---------- Stage 1: builder ----------
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build

# 先只拷依赖声明，利用 layer 缓存：改代码不用重装依赖
COPY backend/pyproject.toml ./backend/pyproject.toml
COPY backend/app/__init__.py ./backend/app/__init__.py

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip setuptools wheel \
    && /opt/venv/bin/pip install \
        fastapi "uvicorn[standard]" "pydantic>=2.8" pydantic-settings \
        python-dotenv httpx truststore \
        "langgraph>=1.0" "langgraph-checkpoint-sqlite>=3.0" \
        "langchain-core>=0.3" "aiosqlite>=0.20" \
        "mcp>=1.0" "sqlalchemy>=2.0" "sse-starlette>=2.0" \
        "pypdf>=5.0"

# ---------- Stage 2: runtime ----------
FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/backend \
    PATH="/opt/venv/bin:$PATH" \
    APP_HOST=0.0.0.0 \
    APP_PORT=8000 \
    DATABASE_URL=sqlite:////data/app.db

# 非 root 用户：固定 uid，方便宿主机 volume 权限对齐
RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid appuser --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /data /app/backend/data \
    && chown -R appuser:appuser /data /app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=appuser:appuser backend/ ./backend/

USER appuser

# SQLite 持久化目录
VOLUME ["/data"]

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; \
r=urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4); \
sys.exit(0 if r.status==200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
