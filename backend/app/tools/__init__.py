"""工具包入口：导入本模块即完成全部工具注册。

用法：
    from app.tools import registry
    registry.names()              # 全部工具名
    registry.export_schemas()     # 枚举 + JSON Schema
    await registry.execute("search_web", {"query": "..."})
"""

from app.tools import calculator as _calculator  # noqa: F401  注册 calculate
from app.tools import github as _github  # noqa: F401  注册 search_github
from app.tools import github_ext as _github_ext  # noqa: F401  注册 github_releases / github_file
from app.tools import links as _links  # noqa: F401  注册 extract_links
from app.tools import pdf as _pdf  # noqa: F401  注册 fetch_pdf
from app.tools import search as _search  # noqa: F401  注册 search_web
from app.tools import webpage as _webpage  # noqa: F401  注册 fetch_webpage
from app.tools.registry import (
    ToolErrorCode,
    ToolFailure,
    ToolRegistry,
    ToolResult,
    ToolSpec,
    registry,
)

__all__ = [
    "ToolErrorCode",
    "ToolFailure",
    "ToolRegistry",
    "ToolResult",
    "ToolSpec",
    "registry",
]
