"""健康检查路由。"""

from __future__ import annotations

import sys
from datetime import datetime, timezone

from fastapi import APIRouter

from app.database import database

router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict:
    db_ok = database.healthcheck()
    return {
        "status": "ok" if db_ok else "degraded",
        "app": "deep-research-agent",
        "version": "0.8.0",
        "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "database": "ok" if db_ok else "error",
        "ts": datetime.now(timezone.utc).isoformat(),
    }
