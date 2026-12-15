"""MCP Server —— 把研究工具通过 MCP 协议暴露出去（L7）。

设计取舍：
- **复用** app.tools 里的执行器，而不是重写一遍逻辑。MCP 只是「另一条
  发现与调用通道」，工具实现必须唯一，否则直调路径与 MCP 路径结果会漂移
  （L7 验收要求「两条路径结果一致」）。
- 用 ``mcp.server.mcpserver.MCPServer``（MCP SDK v2；v1 叫 FastMCP）。
- 工具签名用 Pydantic 模型显式声明，SDK 会据此生成 JSON Schema。
- **暴露全部 6 个工具**。之前只挂了 4 个、漏掉 ``github_releases`` /
  ``github_file`` —— 恰恰是一手证据（版本演进、规格原文）的主力工具，
  导致「走 MCP」的 agent 比直调少两条最关键的检索通道。

传输方式（stdio 之外，便于接到 Claude Desktop / IDE 等客户端）：
    python -m mcp_server.server                      # 默认 stdio
    python -m mcp_server.server --transport http     # streamable-http
    MCP_TRANSPORT=http MCP_HTTP_PORT=8765 python -m mcp_server.server
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path
from typing import Any

# 允许以 `python mcp_server/server.py` 直接跑时也能 import app.*
_BACKEND = Path(__file__).resolve().parent.parent
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from mcp.server.mcpserver import MCPServer  # noqa: E402

from app.tools import registry  # noqa: E402

logger = logging.getLogger(__name__)

mcp = MCPServer(
    name="deep-research-tools",
    version="1.2.0",
    instructions=(
        "Deep Research Agent 的检索工具集。"
        "search_web 找来源，fetch_webpage 读正文，fetch_pdf 读 PDF，"
        "extract_links 列出页面里的真实链接，search_github 拿仓库指标，"
        "github_releases 取版本发布记录，github_file 读仓库文件原文，"
        "calculate 做四则运算。"
    ),
)


def _payload(result: Any) -> dict[str, Any]:
    """把 ToolResult 转成 MCP 工具返回值（结构化 + 可读文本）。"""
    if result.ok:
        return {"ok": True, "data": result.data}
    return {
        "ok": False,
        "error": result.error,
        "error_code": result.error_code,
    }


# --------------------------------------------------------------------------
# 四个工具：签名与 app/tools 里的 args_model 保持一致
# --------------------------------------------------------------------------


@mcp.tool(
    name="search_web",
    description=(
        "在公网搜索信息，返回若干条 {title, url, snippet, domain}。"
        "适合先广泛找来源，再用 fetch_webpage 读正文。"
    ),
)
async def search_web(query: str, max_results: int = 6) -> dict[str, Any]:
    result = await registry.execute(
        "search_web", {"query": query, "max_results": max_results}
    )
    return _payload(result)


@mcp.tool(
    name="fetch_webpage",
    description=(
        "抓取一个网页并返回其纯文本正文（已剔除导航/脚本等噪声）。"
        "用于深入阅读搜索结果中的具体页面。"
    ),
)
async def fetch_webpage(url: str, max_chars: int = 6000) -> dict[str, Any]:
    result = await registry.execute(
        "fetch_webpage", {"url": url, "max_chars": max_chars}
    )
    return _payload(result)


@mcp.tool(
    name="search_github",
    description=(
        "搜索 GitHub 仓库，返回 star/fork/issue/language/最近更新等客观指标；"
        "也可传 'owner/repo' 查单个仓库详情。"
    ),
)
async def search_github(query: str, max_results: int = 5, sort: str = "stars") -> dict[str, Any]:
    result = await registry.execute(
        "search_github", {"query": query, "max_results": max_results, "sort": sort}
    )
    return _payload(result)


@mcp.tool(
    name="github_releases",
    description=(
        "获取 GitHub 仓库的 release 列表（tag / 发布日期 / 更新说明）。"
        "凡是「版本演进、变更历史、何时发布了什么」类问题，用它拿一手记录。"
        "注意区分协议/规范仓库与 SDK 仓库，它们版本号不是一回事。"
    ),
)
async def github_releases(
    repo: str, limit: int = 10, follow_links: bool = True
) -> dict[str, Any]:
    result = await registry.execute(
        "github_releases",
        {"repo": repo, "limit": limit, "follow_links": follow_links},
    )
    return _payload(result)


@mcp.tool(
    name="github_file",
    description=(
        "读取 GitHub 仓库中某个文件的原文（如 CHANGELOG.md、spec 文档、README）。"
        "需要一手规格说明或完整变更清单时使用；focus 可指定想找的关键词。"
    ),
)
async def github_file(
    repo: str, path: str, ref: str = "", max_chars: int = 8000, focus: str = ""
) -> dict[str, Any]:
    result = await registry.execute(
        "github_file",
        {
            "repo": repo,
            "path": path,
            "ref": ref,
            "max_chars": max_chars,
            "focus": focus,
        },
    )
    return _payload(result)


@mcp.tool(
    name="fetch_pdf",
    description=(
        "抓取并解析 PDF 正文（论文 / 白皮书 / 规范草案）。"
        "搜索结果里指向 .pdf 的一手材料用它读，别用 fetch_webpage（会得到乱码）。"
    ),
)
async def fetch_pdf(url: str, max_chars: int = 8000, pages: int = 0) -> dict[str, Any]:
    result = await registry.execute(
        "fetch_pdf", {"url": url, "max_chars": max_chars, "pages": pages}
    )
    return _payload(result)


@mcp.tool(
    name="extract_links",
    description=(
        "列出某个页面里真实存在的链接（可按 changelog/release/spec 过滤）。"
        "不知道一手文档的确切路径时先用它，不要靠猜 URL。"
    ),
)
async def extract_links(
    url: str, keyword: str = "", same_domain: bool = True, max_results: int = 20
) -> dict[str, Any]:
    result = await registry.execute(
        "extract_links",
        {
            "url": url,
            "keyword": keyword,
            "same_domain": same_domain,
            "max_results": max_results,
        },
    )
    return _payload(result)


@mcp.tool(
    name="calculate",
    description="计算一个数学表达式。支持 + - * / // % ** 与括号。",
)
async def calculate(expression: str) -> dict[str, Any]:
    result = await registry.execute("calculate", {"expression": expression})
    return _payload(result)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Deep Research 工具 MCP server")
    parser.add_argument(
        "--transport",
        choices=("stdio", "http", "sse"),
        default=os.environ.get("MCP_TRANSPORT", "stdio"),
        help="stdio（默认，给本仓库自己的 client 用）/ http（streamable-http，给第三方客户端用）",
    )
    parser.add_argument(
        "--host", default=os.environ.get("MCP_HTTP_HOST", "127.0.0.1")
    )
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("MCP_HTTP_PORT", "8765"))
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass

    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,  # stdout 是 MCP 协议通道，日志绝不能污染
        format="%(levelname)s %(name)s: %(message)s",
    )

    args = _parse_args(argv)
    transport = "streamable-http" if args.transport == "http" else args.transport
    logger.info(
        "MCP server 启动（%s），已注册工具：%s",
        transport,
        ", ".join(registry.names()),
    )
    if transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(transport=transport, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
