"""extract_links 工具：从一个页面里抽出候选链接。

真实痛点（README 里记过）：模型想读某个项目的 CHANGELOG，但不知道确切路径，
于是一次次猜 ``CHANGELOG.md``、``docs/CHANGELOG.md``、``docs/changelog.md``，
每猜错一次就是一次 404 往返。

这个工具把「猜路径」换成「问页面」：先读项目首页 / 文档索引，再把页面里
真实存在的链接列出来（可按关键词过滤），模型直接在候选里选。
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin, urlparse

from pydantic import BaseModel, Field, field_validator

from app.tools._http import domain_of, fetch
from app.tools.registry import ToolErrorCode, ToolFailure, ToolSpec, registry

_ANCHOR = re.compile(r"<a\b[^>]*?href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
_TAG = re.compile(r"<[^>]+>")
_SKIP_SCHEMES = ("javascript:", "mailto:", "tel:", "#")


class ExtractLinksArgs(BaseModel):
    url: str = Field(..., description="要抽链接的页面 URL")
    keyword: str = Field(
        "",
        description=(
            "可选：只保留链接地址或文字里含该关键词的（如 changelog / release / spec / docs）"
        ),
    )
    same_domain: bool = Field(True, description="只要同域链接（通常更相关）")
    max_results: int = Field(20, ge=1, le=50)

    @field_validator("url")
    @classmethod
    def _must_be_url(cls, v: str) -> str:
        v = v.strip()
        if not v.startswith(("http://", "https://")):
            raise ValueError("url 必须以 http:// 或 https:// 开头")
        return v


def parse_links(
    html: str,
    base_url: str,
    *,
    keyword: str = "",
    same_domain: bool = True,
    max_results: int = 20,
) -> list[dict[str, Any]]:
    """从 HTML 里抽 ``[{url, text, same_domain}]``（纯函数，便于测试）。"""
    base_host = domain_of(base_url)
    kw = keyword.strip().lower()
    seen: set[str] = set()
    out: list[dict[str, Any]] = []

    for href, raw_text in _ANCHOR.findall(html):
        href = href.strip()
        if not href or href.lower().startswith(_SKIP_SCHEMES):
            continue
        absolute = urljoin(base_url, href)
        if not absolute.startswith(("http://", "https://")):
            continue
        # 去掉锚点，避免同一页出现几十条 #section
        absolute = absolute.split("#", 1)[0]
        if absolute in seen:
            continue
        seen.add(absolute)

        text = _TAG.sub("", raw_text)
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) > 120:
            text = text[:120] + "…"

        is_same = domain_of(absolute) == base_host
        if same_domain and not is_same:
            continue
        if kw and kw not in absolute.lower() and kw not in text.lower():
            continue

        out.append({"url": absolute, "text": text, "same_domain": is_same})

    # 关键词命中的排前面：模型只读前几条，顺序就是重要性
    if kw:
        out.sort(key=lambda x: 0 if kw in x["url"].lower() else 1)
    return out[:max_results]


async def _run(args: ExtractLinksArgs) -> dict[str, Any]:
    html, status, final_url = await fetch(args.url, timeout=35.0)
    if "<a" not in html.lower():
        raise ToolFailure(
            "页面里没有可抽取的链接（可能是纯 JS 渲染）", code=ToolErrorCode.BLOCKED
        )

    links = parse_links(
        html,
        final_url,
        keyword=args.keyword,
        same_domain=args.same_domain,
        max_results=args.max_results,
    )
    if not links:
        raise ToolFailure(
            f"没有匹配的链接（keyword={args.keyword or '无'}）",
            code=ToolErrorCode.NOT_FOUND,
        )

    return {
        "url": final_url,
        "page_title": urlparse(final_url).path or domain_of(final_url),
        "keyword": args.keyword,
        "count": len(links),
        "links": links,
        "status": status,
    }


registry.register(
    ToolSpec(
        name="extract_links",
        description=(
            "列出某个页面里真实存在的链接（可按 changelog/release/spec 等关键词过滤）。"
            "不知道一手文档的确切路径时先用它，不要靠猜 URL。"
        ),
        args_model=ExtractLinksArgs,
        executor=_run,
        timeout_seconds=45.0,
        max_retries=1,
        max_result_chars=8000,
        tags=("web", "navigation"),
    )
)
