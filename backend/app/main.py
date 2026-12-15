"""FastAPI 应用入口（L8）。

启动序列（顺序不能乱）：
1. init_db()          建表
2. install_persister() 事件落库
3. recover_on_startup() 把残留 running 标为 paused
4. 挂路由
"""

from __future__ import annotations

import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.agent import persistence
from app.agent.events import bus
from app.api import artifacts, events, health, runs, settings_routes
from app.config import get_settings
from app.database import database
from app.services.masking import install_log_filter

APP_NAME = "deep-research-agent"
APP_VERSION = "0.8.0"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    stream=sys.stderr,
)
install_log_filter()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("=" * 60)
    logger.info("Deep Research Agent 启动中…")
    database.init_db()
    persistence.install_persister()
    paused = persistence.recover_on_startup()
    if paused:
        logger.warning("有 %d 个 run 因进程重启被标记为 paused，可调用 /resume 恢复", paused)

    # 外部 MCP server（可选，见 MCP_SERVERS）。连不上只记日志，不影响启动。
    try:
        from app.services import mcp_external
        from app.tools import registry

        await mcp_external.register_from_env(registry)
    except Exception as exc:  # noqa: BLE001
        logger.warning("外部 MCP 接入失败（已忽略）：%s: %s", type(exc).__name__, exc)

    logger.info("启动完成")
    logger.info("=" * 60)
    yield
    logger.info("关闭中…")
    try:
        from app.services import mcp_external

        await mcp_external.shutdown()
    except Exception as exc:  # noqa: BLE001
        logger.warning("关闭外部 MCP 时出错（已忽略）：%s", exc)


app = FastAPI(
    title="Deep Research Agent",
    version=APP_VERSION,
    description="多工具自主研究智能体 —— 本地单机单用户",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:8000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Last-Event-ID"],
)

app.include_router(health.router)
app.include_router(runs.router)
app.include_router(events.router)
app.include_router(artifacts.router)
app.include_router(settings_routes.router)


@app.get("/")
def index() -> dict:
    return {
        "app": APP_NAME,
        "version": APP_VERSION,
        "docs": "/docs",
        "health": "/health",
    }


# 生产模式：若前端已构建，直接托管（L9 之后可用）
_FRONTEND_DIST = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
if _FRONTEND_DIST.is_dir():
    app.mount(
        "/assets", StaticFiles(directory=str(_FRONTEND_DIST / "assets")), name="assets"
    )

    @app.get("/app")
    def serve_spa() -> FileResponse:
        return FileResponse(str(_FRONTEND_DIST / "index.html"))
