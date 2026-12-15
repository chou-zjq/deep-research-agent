"""数据库连接与建表（SQLite）。

单进程单用户 → 一个 engine + 一个 Session 工厂足够。
SQLite 需要两个 PRAGMA：
- ``journal_mode=WAL``  读写不互斥（SSE 长连接 + 写事件并存）
- ``busy_timeout``      并发写时等待而不是立刻 SQLITE_BUSY
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.database.models import Base

logger = logging.getLogger(__name__)

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def _resolve_url() -> str:
    """把 ``sqlite:///./data/app.db`` 解析成绝对路径，避免 cwd 变化导致换库。"""
    settings = get_settings()
    url = settings.database_url
    prefix = "sqlite:///"
    if url.startswith(prefix):
        raw = url[len(prefix) :]
        path = Path(raw)
        if not path.is_absolute():
            path = (Path(__file__).resolve().parent.parent.parent / raw).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        return f"{prefix}{path}"
    return url


def get_engine() -> Engine:
    global _engine
    if _engine is not None:
        return _engine

    url = _resolve_url()
    logger.info("SQLite: %s", url)
    engine = create_engine(
        url,
        echo=False,
        future=True,
        connect_args={"check_same_thread": False, "timeout": 15.0},
    )

    @event.listens_for(engine, "connect")
    def _set_pragma(dbapi_conn, _record):  # noqa: ANN001
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()

    _engine = engine
    return engine


def get_session_factory() -> sessionmaker[Session]:
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            bind=get_engine(), autoflush=False, autocommit=False, expire_on_commit=False
        )
    return _SessionLocal


@contextmanager
def session_scope() -> Iterator[Session]:
    """事务作用域：正常提交，异常回滚，最后关闭。"""
    factory = get_session_factory()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db() -> None:
    """建表（幂等）。启动时调用一次。"""
    engine = get_engine()
    Base.metadata.create_all(engine)
    logger.info("数据库表已就绪：%s", ", ".join(sorted(Base.metadata.tables)))


def reset_db() -> None:
    """仅供测试：删表重建。"""
    engine = get_engine()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)


def healthcheck() -> bool:
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.error("数据库健康检查失败：%s", exc)
        return False
